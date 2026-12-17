import contextlib
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from typing import Any

import napari
from napari.components.viewer_model import ViewerModel
from napari.layers import Labels, Layer
from napari.qt import QtViewer
from napari.utils.colormaps import Colormap
from napari.utils.events import Event, EventEmitter
from napari.utils.events.event import WarningEmitter
from psygnal.containers import Selection
from qtpy.QtWidgets import (
    QHBoxLayout,
    QWidget,
)

from napari_orthogonal_views.attribute_helpers import (
    get_camera,
    get_viewbox_size,
    set_scene_overlay,
)
from napari_orthogonal_views.axes_utils import (
    axes_visible,
    get_axes,
    set_axes_visible,
)
from napari_orthogonal_views.layer_sync_hooks import (
    DEFAULT_LAYER_HOOKS,
    TOOL_PROPERTIES,
)
from napari_orthogonal_views.planes_overlay import PlanesOverlay
from napari_orthogonal_views.viewer_utils import (
    activate_on_hover,
    register_canvas,
)


def copy_layer(layer: Layer, name: str = "") -> Layer:
    """Clone a napari layer from its data (shallow copy, both original layer and copied
    layer share the same underlying data)."""

    copied_layer = Layer.create(*layer.as_layer_data_tuple())
    copied_layer.metadata["viewer_name"] = name

    # connect to the same undo/redo history in the case of labels layers
    if isinstance(layer, Labels):
        copied_layer._undo_history = layer._undo_history
        copied_layer._redo_history = layer._redo_history

    return copied_layer


# Used to copy layers into the orthogonal views unless an application defines its own.
DEFAULT_COPY_LAYER = copy_layer


def hook_name(hook: Callable) -> str:
    """Name a hook after itself, for registrations that do not supply a name."""

    return getattr(hook, "__qualname__", None) or repr(hook)


def _sync_guard(*args: Any, **kwargs: Any) -> None:
    """No-op placeholder slot used to protect real sync handlers from being skipped."""


def _connect_sync_signal(
    signal: Any, handler: Callable
) -> list[tuple[Any, Callable]]:
    """Connect ``handler`` to ``signal``, guarding against psygnal's mid-emit skip.

    For psygnal signals (napari >= 0.7) a throwaway :func:`_sync_guard` slot is
    connected first so it, rather than the real ``handler``, absorbs the slot that
    napari skips when it disconnects its lazy overlay callback during emission.

    Returns the ``(signal, slot)`` pairs that were connected so the caller can
    track them and disconnect them again during cleanup.
    """

    connected: list[tuple[Any, Callable]] = []

    # psygnal SignalInstance exposes ``_slots``; napari 0.6.x EventEmitter does not
    # and is unaffected by the skip, so the guard is psygnal-only.
    if hasattr(signal, "_slots"):
        with contextlib.suppress(TypeError, ValueError):
            signal.connect(_sync_guard, unique=True, check_nargs=False)
            connected.append((signal, _sync_guard))
    signal.connect(handler)
    connected.append((signal, handler))
    return connected


def _iter_event_signals(events_obj: Any) -> Iterator[tuple[str, Any]]:
    """Yield (name, signal) pairs across napari versions. Napari 0.6.x has a dictionary
    with emitters, but napari >= 0.7.x uses SignalGroups, so we need to check for both.
    """
    # napari 0.6.x: dict-like emitters
    if hasattr(events_obj, "emitters"):
        yield from events_obj.emitters.items()
        return

    # napari 0.7.x: SignalGroup (attribute-based)
    for name in dir(events_obj):
        if name.startswith("_"):
            continue
        sig = getattr(events_obj, name, None)
        if hasattr(sig, "connect"):
            yield name, sig


def get_property_names(
    obj: Any, include_nested: bool = True
) -> list[str | dict[str, list[str]]]:
    """
    Return properties that emit events on the given object.

    For Layer objects with include_nested=True, automatically discovers nested
    EventedModel objects like TextManager and returns their properties as dicts:
    {nested_attr: [properties]}

    For layers: only include settable properties.
    For nested objects: include public properties. Colormap and Selection are skipped
    because these cannot sync reliably as properties and need their own functions instead.
    Deprecated properties are skipped by checking for WarningEmitters.

    Args:
        obj: The object to analyze (Layer or nested EventedModel)
        include_nested: If True and obj is a Layer, auto-discover nested EventedModels

    Returns:
        List mixing strings (property names) and dicts ({nested_attr: [properties]})
    """

    emitter_list: list[str | dict[str, list[str]]] = []

    if not hasattr(obj, "events"):
        return emitter_list

    # Skip specific properties that cannot sync because they are not shown on ortho views
    skip_props = {"thumbnail", "name", "scale_factor"}
    if isinstance(obj, Layer):
        # A layer's own mode and visibility are synced by the layer_tool hook instead,
        # because assigning them has side effects (see sync_layer_tool). Only a layer's
        # own: nested models keep their 'visible' (overlays, text).
        skip_props |= TOOL_PROPERTIES
    added_props = set()

    # properties napari has deprecated
    deprecated_props = set()

    klass = obj.__class__

    # Collect signal-backed properties
    for event_name, _signal in _iter_event_signals(obj.events):
        if event_name in skip_props or event_name.startswith("_"):
            continue

        # filter out properties that trigger a WarningEmitter
        if isinstance(_signal, WarningEmitter):
            deprecated_props.add(event_name)
            continue

        if event_name in added_props:
            continue

        # For napari layers only include real settable properties
        klass_attr = getattr(klass, event_name, None)
        if isinstance(klass_attr, property):
            if klass_attr.fset is not None:
                emitter_list.append(event_name)
                added_props.add(event_name)

        # Non-Layer EventedModel-like objects
        elif not isinstance(obj, Layer) and hasattr(obj, event_name):
            emitter_list.append(event_name)
            added_props.add(event_name)

    # Nested EventedModels
    if include_nested and isinstance(obj, Layer):
        # find all public attributes
        for attr_name in dir(obj):
            # skip  private attributes, special cases, already added properties and constants
            if (
                attr_name.startswith("_")
                or attr_name in skip_props
                or attr_name in added_props
                or attr_name in deprecated_props
                or attr_name.isupper()
            ):
                continue

            attr = getattr(obj, attr_name)

            # Skip Colormap objects (points.face_colormap, border_colormap) because these
            # cannot sync reliably. Image layers should not be affected by this. Also skip
            # the Points 'selected_data' selection, because it only syncs the 'active'
            # element, which does not work for multi-selection.
            if isinstance(attr, Colormap | Selection):
                continue

            # Skip viewers: a layer may hold a reference to the viewer it belongs to
            # (napari does not, but subclasses might), so skip this explicitly.
            if isinstance(attr, ViewerModel):
                continue

            # detect nested evented objects
            if (
                hasattr(attr, "events")
                and not isinstance(attr, Layer)
                and not callable(attr)
            ):
                nested_props = get_property_names(attr, include_nested=False)
                if nested_props:
                    emitter_list.append({attr_name: nested_props})
    return emitter_list


class ViewerModelContainer:
    """
    A container that holds a ViewerModel and manages synchronization.
    """

    def __init__(
        self,
        title: str,
        sync_filters=None,
        layer_hooks: dict[str, tuple[type, Callable | None]] | None = None,
        copy_layer: Callable[[Layer, str], Layer] | None = None,
    ):
        self.title = title
        self.viewer_model = ViewerModel(title)
        set_axes_visible(self.viewer_model, True)
        self._block = False
        self.sync_filters = sync_filters or {}

        # Register per-layer-type behaviour.
        self._layer_hooks = (
            dict(DEFAULT_LAYER_HOOKS) if layer_hooks is None else layer_hooks
        )

        # How a layer is copied into this viewer model.
        self.copy_layer = copy_layer or DEFAULT_COPY_LAYER

        # Track every (signal, slot) connection made on the original layers and
        # their nested objects, keyed by id(orig_layer), so they can be
        # disconnected again when the layer is removed.
        self._layer_connections: dict[int, list[tuple[Any, Callable]]] = {}

        # Non-connection cleanup for the same layers (e.g. restoring methods that
        # were wrapped on the original layer), keyed by id(orig_layer) as well.
        self._layer_teardowns: dict[int, list[Callable]] = {}

        # Put all copies of the original layers in a dict by id, for lookup.
        self.copies: dict[int, Layer] = {}

        # Add crosshairs/planes overlay (initially invisible)
        self.planes_overlay = PlanesOverlay(blending="translucent")
        set_scene_overlay(self.viewer_model, "planes", self.planes_overlay)

    def _setup_property_sync(
        self,
        source_obj: Any,
        target_obj: Any,
        prop_name: str,
        forward: bool = True,
        reverse: bool = True,
        bucket: list[tuple[Any, Callable]] | None = None,
    ) -> None:
        """Set up bidirectional syncing for a single property between two objects.

        Args:
            source_obj (Layer or EventedModel): Object to sync from
            target_obj (Layer or EventedModel): Object to sync to
            prop_name (str): Name of the property to sync
            forward (bool): whether to set up forward syncing
            reverse (bool): whether to set up reverse syncing
            bucket (list): optional list to record created (signal, slot)
                connections in, so they can be disconnected on cleanup.
        """
        if not hasattr(source_obj, "events") or not hasattr(
            source_obj.events, prop_name
        ):
            return

        def get_signal(obj: Any, name: str) -> Any | None:
            if not hasattr(obj, "events"):
                return None

            events = obj.events

            # 0.6.x
            if hasattr(events, "emitters"):
                return events.emitters.get(name, None)

            # >=0.7.0
            return getattr(events, name, None)

        # Forward sync from source -> target
        if forward:
            # initial sync (skip current_size because it triggers immediate updates on a
            # layer that is not ready yet)
            if prop_name != "current_size" and hasattr(target_obj, prop_name):
                setattr(
                    target_obj,
                    prop_name,
                    getattr(source_obj, prop_name),
                )

            signal = get_signal(source_obj, prop_name)

            if signal is not None and hasattr(signal, "connect"):
                made = _connect_sync_signal(
                    signal,
                    partial(
                        self._sync_property,
                        prop_name,
                        source_obj,
                        target_obj,
                    ),
                )
                if bucket is not None:
                    bucket.extend(made)

        # Reverse sync: target → source
        if reverse and hasattr(target_obj, "events"):
            signal = get_signal(target_obj, prop_name)

            if signal is not None and hasattr(signal, "connect"):
                made = _connect_sync_signal(
                    signal,
                    partial(
                        self._sync_property,
                        prop_name,
                        target_obj,
                        source_obj,
                    ),
                )
                if bucket is not None:
                    bucket.extend(made)

    def _sync_layer_properties(
        self,
        orig_layer: Layer,
        copied_layer: Layer,
        bucket: list[tuple[Any, Callable]] | None = None,
    ) -> None:
        """Sync properties between orig_layer and copied_layer, applying optional
        sync_filters. Automatically discovers and syncs nested object properties.

        Nested properties are filtered as well: ``"*"`` blocks them along with
        everything else, and they can be named individually as ``"<attr>.<property>"``
        (e.g. ``"text.size"``).

        Args:
            orig_layer: Original layer to sync from
            copied_layer: Copied layer to sync to
            bucket (list): optional list to record created (signal, slot)
                connections in, so they can be disconnected on cleanup.
        """

        def is_excluded(layer, prop, direction):
            """Check whether to skip syncing a property in a given direction."""
            for cls, rules in self.sync_filters.items():
                if isinstance(layer, cls):
                    excluded = rules.get(f"{direction}_exclude", set())
                    if excluded == "*":  # block all
                        return True
                    if prop in excluded:
                        return True
            return False

        # Sync layer properties (including nested properties automatically discovered)
        for item in get_property_names(orig_layer):
            if isinstance(item, dict):
                # Handle nested properties: {nested_attr_name: [properties]}
                for nested_attr, nested_props in item.items():
                    if hasattr(orig_layer, nested_attr) and hasattr(
                        copied_layer, nested_attr
                    ):
                        orig_nested = getattr(orig_layer, nested_attr)
                        copied_nested = getattr(copied_layer, nested_attr)

                        for prop_name in nested_props:
                            if hasattr(orig_nested, prop_name) and hasattr(
                                copied_nested, prop_name
                            ):
                                nested_name = f"{nested_attr}.{prop_name}"
                                self._setup_property_sync(
                                    orig_nested,
                                    copied_nested,
                                    prop_name,
                                    not is_excluded(
                                        orig_layer, nested_name, "forward"
                                    ),
                                    not is_excluded(
                                        orig_layer, nested_name, "reverse"
                                    ),
                                    bucket=bucket,
                                )
            else:
                # Handle regular layer properties
                property_name = item
                forward_sync = not is_excluded(
                    orig_layer, property_name, "forward"
                )
                reverse_sync = not is_excluded(
                    orig_layer, property_name, "reverse"
                )
                self._setup_property_sync(
                    orig_layer,
                    copied_layer,
                    property_name,
                    forward_sync,
                    reverse_sync,
                    bucket=bucket,
                )

    @contextlib.contextmanager
    def blocked(self) -> Iterator[None]:
        """Suppress this container's sync handlers for the duration of the block.

        Syncing writes to a layer, which makes that layer emit, which would sync
        straight back. Handlers therefore check ``self._block`` and return early out if it
        is set to True. The flag is per container, so blocking one orthogonal view does
        not stop a change from reaching the other (VM1 -> orig -> VM1 is blocked, but
        VM1 -> orig -> VM2 is not).
        """

        self._block = True
        try:
            yield
        finally:
            self._block = False

    def _sync_name(
        self, orig_layer: Layer, copied_layer: Layer, event: Event
    ) -> None:
        """Forward the renaming event from original layer to copied layer"""

        copied_layer.name = orig_layer.name

    def _sync_property(
        self,
        property_name: str,
        source_layer: Layer,
        target_layer: Layer,
        _event: Event,
    ) -> None:
        """Sync a property of a layer in this viewer model.

        Args:
            property_name (str): name of the to be synced property.
            source_layer (napari.layers.Layer): layer to copy from.
            target_layer (napari.layers.Layer): layer to copy to.

        """

        if self._block:
            return

        with self.blocked():
            if (
                property_name == "data"
                and target_layer.data is source_layer.data
            ):
                # The two layers hold the very same array, so an edit made in place is
                # already in both. Assigning it again would only redo the layer's
                # dims/extent bookkeeping, so refresh the target instead.
                target_layer.refresh()

                if target_layer not in self.viewer_model.layers:
                    # The target is the layer on the main viewer, the only one the
                    # other orthogonal views listen to, so it has to emit the event.
                    target_layer.events.data(value=target_layer.data)
            else:
                setattr(
                    target_layer,
                    property_name,
                    getattr(source_layer, property_name),
                )

    def set_layer_hooks(
        self, hooks: dict[str, tuple[type, Callable | None]] | None
    ) -> None:
        """Replace the whole layer hook registry, ``{name: (layer_type, hook)}``.

        The registry is stored by reference (not copied) so hooks registered, replaced
        or disabled after the orthogonal views are shown still reach the layers added
        afterwards. Passing None restores the built-in hooks.
        """

        self._layer_hooks = (
            dict(DEFAULT_LAYER_HOOKS) if hooks is None else hooks
        )

    @staticmethod
    def _register_hook_result(
        result: Iterable[tuple[Any, Callable] | Callable] | None,
        bucket: list[tuple[Any, Callable]],
        teardowns: list[Callable],
    ) -> None:
        """Record whatever a layer hook did, so it can be undone again on cleanup.

        To allow cleanup of a hook after the layer is removed, the hook returns an
        iterable containing:
        - ``(signal, handler)`` pairs it connected, and/or
        - zero-argument callables that undo anything else it changed.

        Returning None means the hook left nothing behind.

        Args:
            result: whatever the hook returned.
            bucket (list): list collecting the (signal, slot) connections of this layer.
            teardowns (list): list collecting the cleanup callables of this layer.

        Raises:
            TypeError: if the hook returned anything else. Signals are callable, so a
                single ``(signal, handler)`` pair returned outside a list would
                otherwise be taken apart and its signal emitted during cleanup.
        """

        for item in result or ():
            if isinstance(item, tuple) and len(item) == 2:
                bucket.append(item)
            elif callable(item) and not hasattr(item, "connect"):
                teardowns.append(item)
            else:
                raise TypeError(
                    "a layer hook must return (signal, handler) pairs and/or "
                    f"zero-argument callables, got {item!r}; a single pair has "
                    "to be returned inside a list"
                )

    def add_layer(self, orig_layer: Layer, index: int) -> None:
        """Set the layers of the contained ViewerModel."""

        copied_layer = self.copy_layer(orig_layer, self.title)
        self.viewer_model.layers.insert(index, copied_layer)
        self.copies[id(orig_layer)] = copied_layer

        # Collect every connection made for this layer so it can be cleaned up
        # again when the layer is removed (see remove_layer_connections).
        bucket = self._layer_connections.setdefault(id(orig_layer), [])
        teardowns = self._layer_teardowns.setdefault(id(orig_layer), [])

        # sync name
        def sync_name_wrapper(event):
            return self._sync_name(orig_layer, copied_layer, event)

        orig_layer.events.name.connect(sync_name_wrapper)
        bucket.append((orig_layer.events.name, sync_name_wrapper))

        # sync properties
        self._sync_layer_properties(orig_layer, copied_layer, bucket)

        # Special handling based on layer type, in registration order: the built-in
        # behaviour first, then whatever the application registered.
        for hook in self._hooks_for(orig_layer):
            self._register_hook_result(
                hook(orig_layer, copied_layer), bucket, teardowns
            )

    def _hooks_for(self, layer: Layer) -> Iterator[Callable]:
        """Yield the hooks that apply to ``layer``, in registration order.

        Disabled entries (hook set to None) are skipped, which is how a built-in
        behaviour is switched off by an application that handles it itself.
        """

        for layer_type, hook in self._layer_hooks.values():
            if hook is not None and isinstance(layer, layer_type):
                yield hook

    def _cleanup_layer(self, key: int) -> None:
        """Disconnect the tracked connections and run the teardowns stored under
        ``key`` (an id(orig_layer))."""

        for signal, handler in self._layer_connections.pop(key, []):
            with contextlib.suppress(ValueError, RuntimeError, TypeError):
                signal.disconnect(handler)

        for teardown in self._layer_teardowns.pop(key, []):
            with contextlib.suppress(ValueError, RuntimeError, TypeError):
                teardown()

    def remove_layer_connections(self, orig_layer: Layer) -> None:
        """Disconnect and forget every sync connection made for ``orig_layer``.

        Called when a layer is removed from the main viewer so the connections on
        the original layer (and its nested objects) do not outlive the copied layer
        and keep mutating/referencing it.
        """

        self._cleanup_layer(id(orig_layer))

    def disconnect_all(self) -> None:
        """Disconnect every tracked sync connection across all layers."""

        for key in dict.fromkeys(
            (*self._layer_connections, *self._layer_teardowns)
        ):
            self._cleanup_layer(key)


class OrthoViewWidget(QWidget):
    """Secondary viewer widget to hold another canvas showing the same data as the viewer
    but in a different orientation."""

    def __init__(
        self,
        viewer: napari.Viewer,
        order=(-2, -3, -1),
        sync_axes: list[int] | None = None,
        sync_filters: dict | None = None,
        layer_hooks: dict[str, tuple[type, Callable | None]] | None = None,
        copy_layer: Callable[[Layer, str], Layer] | None = None,
    ):
        super().__init__()
        self.viewer = viewer
        set_axes_visible(self.viewer, True)

        # Connections on the main viewer, tracked so cleanup() releases them again
        self._connections: list[tuple[EventEmitter, Callable]] = []
        self._connect(
            get_axes(self.viewer).events.visible,
            self._set_orth_views_dims_order,
        )
        self.order = order
        if sync_axes is None:
            sync_axes = [0]
        self.sync_axes = sync_axes
        self._grid_syncing = False
        self._block_camera = False
        # create container to store viewer model in
        self.vm_container = ViewerModelContainer(
            title="orthogonal view",
            sync_filters=sync_filters,
            layer_hooks=layer_hooks,
            copy_layer=copy_layer,
        )

        # Create QtViewer instance with viewer model
        self.qt_viewer = QtViewer(self.vm_container.viewer_model)
        register_canvas(self.qt_viewer)  # route shortcuts to hovered canvas
        activate_on_hover(self.qt_viewer)  # activate without clicking
        self.qt_viewer.setAcceptDrops(False)  # no drag and drop here

        # Set layout
        layout = QHBoxLayout()
        layout.addWidget(self.qt_viewer)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)

        # Add the layers currently in the viewer
        for i, layer in enumerate(self.viewer.layers):
            self.vm_container.add_layer(layer, i)

        # Make the copy of the active layer active
        active_layer = self.viewer.layers.selection.active
        if active_layer is not None:
            self.vm_container.viewer_model.layers.selection.active = (
                self.vm_container.copies.get(id(active_layer))
            )

        ## Connect to events

        # Layer events
        self._connect(self.viewer.layers.events.inserted, self._layer_added)
        self._connect(self.viewer.layers.events.removed, self._layer_removed)
        self._connect(self.viewer.layers.events.moved, self._layer_moved)
        self._connect(
            self.viewer.layers.selection.events.active,
            self._layer_selection_changed,
        )

        # Viewer events
        self._connect(
            self.viewer.dims.events.current_step, self._update_current_step
        )
        self._connect(
            self.vm_container.viewer_model.dims.events.current_step,
            self._update_current_step,
        )  # reverse dims sync
        self._connect(
            self.viewer.dims.events.axis_labels, self._sync_axis_labels
        )  # follow renames made on the main viewer's sliders
        self._connect(
            self.vm_container.viewer_model.dims.events.axis_labels,
            self._sync_axis_labels,
        )  # reverse sync: renames made on this view's own sliders
        self._connect(
            self.viewer.dims.events.last_used, self._update_last_used
        )
        self._connect(
            self.vm_container.viewer_model.dims.events.last_used,
            self._update_last_used,
        )  # reverse sync

        # Adjust dimension order for orthogonal views, also when switching 2D/3D
        self._connect(
            self.vm_container.viewer_model.dims.events.ndisplay,
            self._set_orth_views_dims_order,
        )
        self._set_orth_views_dims_order()

        # Position dims to where the main viewer is looking without syncing it back
        with self.vm_container.viewer_model.dims.events.current_step.blocker(
            self._update_current_step
        ):
            self.vm_container.viewer_model.dims.point = self.viewer.dims.point

        # reset the view to frame the data in the orthogonal view as well
        self.vm_container.viewer_model.reset_view()

    def _connect(self, emitter: EventEmitter, handler: Callable) -> None:
        """Connect an event emitter to a function handler and add it to the list of
        connections."""

        emitter.connect(handler)
        self._connections.append((emitter, handler))

    def _disconnect(self, emitter: EventEmitter, handler: Callable) -> None:
        """Disconnect an event emitter to a function handler and remove it from the list
        of connections."""

        with contextlib.suppress(ValueError):
            emitter.disconnect(handler)
            self._connections.remove((emitter, handler))

    def _set_orth_views_dims_order(self) -> None:
        """Set the order of the dims in the orthogonal views, using the axis order
        attribute.

        In 2D, this rearranged order makes the view show a reflected plane, mirroring and
        rotating the object.
        In 3D, we want to show the same object but viewed from orthogonal angles, so we
        should use the main viewer's order + camera angles, instead of the mirrored view.
        """

        model = self.vm_container.viewer_model
        if len(self.viewer.dims.order) > 2:
            m_order = list(self.viewer.dims.order)
            if model.dims.ndisplay == 2:
                # use model 'reflected' axis order (e.g. xz view)
                m_order = list(m_order)
                m_order[-3:] = (
                    m_order[self.order[0]],
                    m_order[self.order[1]],
                    m_order[self.order[2]],
                )

            model.dims.order = m_order

        self._sync_axis_labels()

        # whether or not the axis should be visible
        set_axes_visible(
            self.vm_container.viewer_model, axes_visible(self.viewer)
        )

    def _sync_axis_labels(self, event: Event | None = None) -> None:
        """Sync the axis labels between the main viewer and the orthogonal view.

        Labels are indexed by world axis, like ``dims.point`` and ``dims.range``,
        so they carry across without reordering, and rolling the dim order leaves
        them alone.

        Args:
            event (Event | None): The axis_labels event that triggered the sync,
                whose source decides the direction. None when called directly, to
                push the main viewer's labels out to this view.
        """

        model_dims = self.vm_container.viewer_model.dims
        from_model = event is not None and event.source is model_dims
        source = model_dims if from_model else self.viewer.dims
        target = self.viewer.dims if from_model else model_dims

        labels = tuple(source.axis_labels)

        # The two models can disagree on ndim for as long as it takes a layer to be
        # copied across; the sync that follows the copy settles it.
        if len(labels) != target.ndim:
            return

        # Already in sync.
        if tuple(target.axis_labels) == labels:
            return

        target.axis_labels = labels

    def _layer_selection_changed(self, event: Event) -> None:
        """Update of current active layers"""

        if event.value is None:
            self.vm_container.viewer_model.layers.selection.active = None
            return

        copied = self.vm_container.copies.get(id(event.value))
        if copied is not None:
            self.vm_container.viewer_model.layers.selection.active = copied

    def _layer_added(self, event: Event) -> None:
        """Add layer to additional other viewer models"""

        if id(event.value) not in self.vm_container.copies:
            self.vm_container.add_layer(event.value, event.index)

        self._set_orth_views_dims_order()

    def _layer_removed(self, event: Event) -> None:
        """Remove layer in all viewer models"""

        # Disconnect the sync connections made on the original layer so they don't
        # outlive the removed copied layer.
        self.vm_container.remove_layer_connections(event.value)

        copied = self.vm_container.copies.pop(id(event.value), None)
        if copied in self.vm_container.viewer_model.layers:
            self.vm_container.viewer_model.layers.remove(copied)
        self._set_orth_views_dims_order()

    def _layer_moved(self, event: Event) -> None:
        """Update order of layers in all viewer models"""

        dest_index = (
            event.new_index
            if event.new_index < event.index
            else event.new_index + 1
        )
        self.vm_container.viewer_model.layers.move(event.index, dest_index)

    def _update_last_used(self, event: Event) -> None:
        """Sync the last used dimension between the viewers, so that the sliders are synchronized. If the last used dimension is not shared, the last nondisplayed dimension should correspond to the top slider (the synced dim) so we can use that instead."""

        source = event.source
        last_used = source.last_used

        for model in (self.viewer, self.vm_container.viewer_model):
            if model.dims is source:
                continue
            if model.dims.last_used == last_used:
                continue

            # if the models share that dim as a non displayed dim, set it here. If they do not share it, set the last non displayed axis if available
            if last_used in model.dims.not_displayed:
                model.dims.last_used = last_used
            elif len(model.dims.not_displayed) > 0:
                model.dims.last_used = model.dims.not_displayed[-1]
            elif len(model.dims.displayed) > 0:
                model.dims.last_used = model.dims.displayed[-1]

    def _update_current_step(self, event: Event) -> None:
        """Sync the current step between the main viewer and the orthogonal view.

        Sync using world coordinates (dims.point) rather than step indices
        (current_step) because each viewer model may have different dims.range
        values due to different layer scales or orientations. Syncing step
        indices directly would result in incorrect world positions.

        The point is read from the source rather than rebuilt from the event, so that
        the position another listener moved to in reaction to this change is the
        one passed on, instead of the position the event was emitted with.
        """

        source = event.source
        point = tuple(source.point)

        for model in (self.viewer, self.vm_container.viewer_model):
            # the emitting view is already at this point by definition
            if model.dims is source:
                continue

            # this view has updated already, so no need to update it again
            if tuple(model.dims.point) == point:
                continue

            with self._camera_sync_blocked():
                # Set world coordinates - napari will convert to appropriate steps
                # for this model's dims.range
                model.dims.point = point

                # check if the camera center is in the field of view, if not, adjust
                camera = get_camera(model)
                camera_center = list(camera.center)
                new_y_center, new_x_center = check_center(
                    model, model.dims.current_step
                )
                camera_center[-2] = new_y_center
                camera_center[-1] = new_x_center
                camera.center = camera_center

    @contextlib.contextmanager
    def _camera_sync_blocked(self) -> Iterator[None]:
        """Hold off the camera syncing of CameraWidget while the camera is being
        set."""

        previous, self._block_camera = self._block_camera, True
        try:
            yield
        finally:
            self._block_camera = previous

    def sync_event(
        self,
        source_emitter: EventEmitter,
        target_callable: Callable,
        sync: bool,
        key_label: str | None = None,
    ) -> None:
        """
        Connect or disconnect an event from a source emitter to a target callable.

        Args:
            source_emitter (napari EventEmitter)
                The source event emitter (e.g., viewer.[scene].camera.events.zoom).
            target_callable (callable)
                Function to call when the source event fires.
                Signature: target_callable(event)
            sync (bool):
                True to connect, False to disconnect.
            key_label (str): optional name to store this connection by.
        """

        if not hasattr(self, "_sync_handlers"):
            # maps key_label -> (emitter, handler)
            self._sync_handlers = {}

        if key_label is None:
            key_label = id(target_callable)

        if sync:
            if key_label in self._sync_handlers:
                return  # do not allow duplicate connections

            def handler(event, _fn=target_callable):
                _fn(event)

            # Store the actual emitter reference
            self._sync_handlers[key_label] = (source_emitter, handler)
            self._connect(source_emitter, handler)
        else:
            if key_label not in self._sync_handlers:
                return

            emitter, handler = self._sync_handlers.pop(key_label)
            self._disconnect(emitter, handler)

    def cleanup(self) -> None:
        """Disconnect from all signals and clear the list"""

        for sig, handler in self._connections:
            with contextlib.suppress(ValueError):
                sig.disconnect(handler)

        self._connections.clear()

        # Also disconnect the per-layer sync connections made on the original
        # layers (and their nested objects), which are tracked separately.
        self.vm_container.disconnect_all()


def check_center(model: ViewerModel, coords: list[int]) -> tuple[int, int]:
    """Check if the given coordinates are in the current field of view, and if not adjust
    the camera center

    Args:
        coords (list[int]): list of current step coordinates to check.

    Returns:
        tuple [int, int]: (updated) y and x center coordinates to ensure the coordinates
        are visible.
    """

    view_box = get_viewbox_size(model)
    camera = get_camera(model)
    zoom = camera.zoom
    center = camera.center
    h = view_box[0] / zoom
    w = view_box[1] / zoom
    min_h = center[-2] - (h / 2)
    max_h = center[-2] + (h / 2)
    min_w = center[-1] - (w / 2)
    max_w = center[-1] + (w / 2)

    order = model.dims.order
    step = [model.dims.range[r].step for r in range(len(order))]
    coords_reordered = [coords[i] * step[i] for i in order]

    y_in_view = coords_reordered[-2] > min_h and coords_reordered[-2] < max_h
    x_in_view = coords_reordered[-1] > min_w and coords_reordered[-1] < max_w

    new_x_center = coords_reordered[-1] if not x_in_view else center[-1]
    new_y_center = coords_reordered[-2] if not y_in_view else center[-2]

    return new_y_center, new_x_center
