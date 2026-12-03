# napari-orthogonal-views

[![License BSD-3](https://img.shields.io/pypi/l/napari-orthogonal-views.svg?color=green)](https://github.com/AnniekStok/napari-orthogonal-views/raw/main/LICENSE)
[![PyPI](https://img.shields.io/pypi/v/napari-orthogonal-views.svg?color=green)](https://pypi.org/project/napari-orthogonal-views)
[![Python Version](https://img.shields.io/pypi/pyversions/napari-orthogonal-views.svg?color=green)](https://python.org)
[![tests](https://github.com/AnniekStok/napari-orthogonal-views/workflows/tests/badge.svg)](https://github.com/AnniekStok/napari-orthogonal-views/actions)
[![codecov](https://codecov.io/gh/AnniekStok/napari-orthogonal-views/branch/main/graph/badge.svg)](https://codecov.io/gh/AnniekStok/napari-orthogonal-views)
[![napari hub](https://img.shields.io/endpoint?url=https://api.napari-hub.org/shields/napari-orthogonal-views)](https://napari-hub.org/plugins/napari-orthogonal-views)
[![npe2](https://img.shields.io/badge/plugin-npe2-blue?link=https://napari.org/stable/plugins/index.html)](https://napari.org/stable/plugins/index.html)
[![Copier](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/copier-org/copier/master/img/badge/badge-grayscale-inverted-border-purple.json)](https://github.com/copier-org/copier)

A napari plugin for dynamically displaying orthogonal views and syncing events between the different viewers.

----------------------------------

This [napari] plugin was generated with [copier] using the [napari-plugin-template].

<img width="1000" height="631" alt="orthoviews" src="https://github.com/user-attachments/assets/682a7e24-c668-4cd3-8ad7-444e1e902ee3" />


<!--
Don't miss the full getting started guide to set up your new package:
https://github.com/napari/napari-plugin-template#getting-started

and review the napari docs for plugin developers:
https://napari.org/stable/plugins/index.html
-->

This plugin is based on this [example](https://napari.org/dev/gallery/multiple_viewer_widget.html), with extra display and synchronization functionalities. The crosshair overlay is based on [this](https://github.com/napari/napari/pull/8017) and [this](https://github.com/napari/napari/blob/9d0c449553eaf1acc3be1bf9bc0c8b3eec05afc6/examples/dev/overlays.py) example.

## Installation

You can install `napari-orthogonal-views` via [pip]:

```
pip install napari-orthogonal-views
```

To install the latest development version:

```
pip install git+https://github.com/AnniekStok/napari-orthogonal-views.git
```

## Usage
This plugin is not discoverable as a widget, but commands are available in Views>Commands Palette (CMD+SHIFT+P):
  - Show Orthogonal Views
  - Hide Orthogonal Views
  - Toggle Orthogonal Views
  - Remove Orthogonal Views

Once shown, it can also be popped up or collapsed using the checkbox in the bottom right corner 'Show orthogonal views'.
The size of the orthogonal view windows can be adjusted by clicking and dragging the small dot in between the views, optionally one or two views can be hidden entirely.
Pressing `T` on the keyboard will center all views to the current mouse location.

By default, all events (including label editing such as painting) are synced across all views. The different views share the same underlying data array and undo/redo history.

### Extra controls and options
The checkboxes in the bottom right corner can be used to toggle the crosshair overlay and axis labels, and to switch camera and display syncing on and off. With camera syncing on, the camera zoom, center, and angles (in 3D only) are synced. Angle syncing ensures that the orthogonal canvases display 90 degree rotations of the views. Turning on display mode syncing ensures that all canvases sync the 2D/3D display, grid mode, and reset function.
Turning on the crosshair display creates different overlays depending on the viewed dimensions and the rendering type (2D or 3D). In 2D, the axis positions are indicated as crosshairs representing a plane normal to that axis. The position of the line thus indicates the position along its corresponding axis (not the axis itself). Moving the slider of the right ortho view (which slices along x) moves the cyan crosshair horizontally (along x). The non-displayed axis (the one that is moved by the slider) is represented as a colored border around the canvas. In 3D, the 1D crosshairs become 2D planes.

The 'Orthoslicing' tab offers plane and range slicing in 3D. In 'slice' mode, a plane is rendered for each activated axis, according to its current position. In 'range' mode, you can set the bounds of each pair of clipping planes to 'crop' the 3D view. Orthoslicing is considered an experimental feature of the plugin.

The 'Screen recording' tab offers a quick way to save a stitched image of the viewer with its orthogonal views. It is also possible to slide along a given axis and record a movie that is saved as a .avi file.

<img width="1000" height="631" alt="orthoslicing" src="https://github.com/user-attachments/assets/7bca8534-ef5c-4175-b51a-d6fd189e3f80" />

### Advanced usage
You can access the orthogonal views via the console:

```
from napari_orthogonal_views.ortho_view_manager import show_orthogonal_views
show_orthogonal_views(viewer)
```

And access the OrthoViewManager via _get_manager:

```
from napari_orthogonal_views.ortho_view_manager import _get_manager
m = _get_manager(viewer)
m.is_shown()
Out[6]: True
```

#### Syncing properties
By default, all layer properties should be synced between the layer on the main viewer and the orthoviews. However, it is possible to have more finegrained control over the synced properties via the `set_sync_filters` function, as long as it is specified *before* the orthogonal views are activated.

For example, to disable syncing of all properties on Tracks layers and specifically the `contour` property on Labels layers:

```
from napari_orthogonal_views.ortho_view_manager import _get_manager
from napari.layers import Tracks, Labels
m = _get_manager(viewer)
sync_filters = {
    Tracks: {
        "forward_exclude": "*",  # disable all forward sync
        "reverse_exclude": "*",  # disable all reverse sync
    },
    Labels: {
        "forward_exclude": "contour" # exclude contour from forward syncing
    },
}
m.set_sync_filters(sync_filters)

```
Then add 3D data (e.g. File > Open Sample > napari builtins > Balls (3D)). Activate the labels layer and change the contour value. You should see that the contour property is not synced from main viewer to orthoviews now.

#### Layer hooks
Some syncing cannot be expressed as a property copy: painting on a Labels layer, undo/redo, and the point selection each need their own wiring, because they do not emit an event that the property syncing can pick up. These are implemented as *layer hooks* in `layer_sync_hooks.py`, and are installed automatically.

A hook is called once per layer, per orthogonal view:

```python
def my_hook(orig_layer, copied_layer):
    # do something to the layers, e.g. connect a signal to a handler
    orig_layer.events.some_signal.connect(my_handler)
    # return a cleanup callable that disconnects the signal again
    return [lambda: orig_layer.events.some_signal.disconnect(my_handler)]
```

Layers can be removed while the orthogonal views stay open, so a hook has to report what it did. It returns an iterable mixing `(signal, handler)` pairs it connected and zero-argument callables that undo anything else; returning `None` means it left nothing behind.

##### Adding behavior
`register_layer_hook` attaches an extra hook to a layer type. This can be useful if you want the main viewer to respond in a certain way to events of specific layer (sub)classes occuring on the ortho views. For example:

```python
from napari_orthogonal_views.ortho_view_manager import _get_manager
from napari.layers import Labels

m = _get_manager(viewer)

def report_clicks(orig_layer, copied_layer):
    def click(layer, event):
        orig_layer.selected_label = layer.get_value(
            event.position,
            view_direction=event.view_direction,
            dims_displayed=event.dims_displayed,
            world=True,
        )

    copied_layer.mouse_drag_callbacks.append(click)
    return [lambda: copied_layer.mouse_drag_callbacks.remove(click)]

m.register_layer_hook(Labels, report_clicks)
```
allows the original layer in the main viewer to respond to click events in the ortho views. The property 'selected_label' will then automatically sync to the ortho views as well.

##### Overriding the built-in behavior
The built-in hooks are keyed by name (`layer_tool`, `labels_undo_redo`, `labels_paint`, `points_selection`) so a single one can be replaced without disturbing the others. Use this to keep the default behavior and add to it:

```python
from napari_orthogonal_views.layer_sync_hooks import sync_labels_paint

def paint_and_recount(orig_layer, copied_layer):
    cleanup = sync_labels_paint(orig_layer, copied_layer)

    def on_paint(_event):
        my_app.recount_labels(orig_layer)

    copied_layer.events.paint.connect(on_paint)
    return [*cleanup, (copied_layer.events.paint, on_paint)]

m.set_layer_hook("labels_paint", paint_and_recount)
```

Passing `None` disables a built-in entirely. `set_layer_hook` and `register_layer_hook` may be called after the orthogonal views are shown; the change then applies to layers added from that point on.

#### Changing the ortho view layer behavior
By default, the plugin will create shallow copies of each layer when activating the orthogonal views. These copies are of the same layer type but share the underlying data arrays with the original, to avoid duplication of the data. `OrthoViewManager.set_copy_layer` allows to change the copy layer function to a custom function. For example, instead of creating a copy of the same layer type, you can specify that the ortho views should make a copy of a specific layer subclass that has its own  behavior, or that certain layer types should not be copied but produce an empty dummy layer in the ortho views instead. If `set_copy_layer` is called after the orthogonal views are shown, the new behavior will be applied to new layers from that point on.

#### Changing the keyboard shortcut for centering the view
The default shortcut `T` to center the views on the mouse cursor might be inconvenient if the plugin is used in combination with other plugins. You can change it to a different key (e.g. `C`) with:

```python
from napari_orthogonal_views.ortho_view_manager import set_center_shortcut
set_center_shortcut("C")
```

## Known issues and ongoing work
- Deprecation warnings on `Window._qt_window`, `LayerList._get_step_size`, `LayerList._get_extent_world` (suppressed for now).
- After removing the OrthoViewManager with `delete_and_cleanup` (Remove Orthogonal Views command), the canvas may become temporarily unresponsive. Clicking outside of Napari and then back on the Napari window usually fixes this.

## Contributing

Contributions are very welcome. Tests can be run with [tox], please ensure
the coverage at least stays the same before you submit a pull request.

## License

Distributed under the terms of the [BSD-3] license,
"napari-orthogonal-views" is free and open source software

## Issues

If you encounter any problems, please [file an issue](https://github.com/AnniekStok/napari-orthogonal-views/issues/) along with a detailed description.

[napari]: https://github.com/napari/napari
[copier]: https://copier.readthedocs.io/en/stable/
[@napari]: https://github.com/napari
[MIT]: http://opensource.org/licenses/MIT
[BSD-3]: http://opensource.org/licenses/BSD-3-Clause
[GNU GPL v3.0]: http://www.gnu.org/licenses/gpl-3.0.txt
[GNU LGPL v3.0]: http://www.gnu.org/licenses/lgpl-3.0.txt
[Apache Software License 2.0]: http://www.apache.org/licenses/LICENSE-2.0
[Mozilla Public License 2.0]: https://www.mozilla.org/media/MPL/2.0/index.txt
[napari-plugin-template]: https://github.com/napari/napari-plugin-template

[napari]: https://github.com/napari/napari
[tox]: https://tox.readthedocs.io/en/latest/
[pip]: https://pypi.org/project/pip/
[PyPI]: https://pypi.org/
