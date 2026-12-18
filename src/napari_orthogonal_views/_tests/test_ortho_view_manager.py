import os
import tempfile
from unittest.mock import patch

import numpy as np
from qtpy.QtWidgets import QWidget

from napari_orthogonal_views.attribute_helpers import get_camera, get_grid
from napari_orthogonal_views.axes_utils import (
    AXES_POSITION,
    HAS_FLOATING_AXES,
    axes_visible,
    get_axes,
)
from napari_orthogonal_views.ortho_view_manager import (
    _get_manager,
    delete_and_cleanup,
    hide_orthogonal_views,
    show_orthogonal_views,
)
from napari_orthogonal_views.ortho_view_widget import OrthoViewWidget


def test_close_viewer(make_napari_viewer, qtbot):
    """Test that closing the viewer does not leak anything"""

    viewer = make_napari_viewer()
    show_orthogonal_views(viewer)
    viewer.close()


def test_close_viewer_after_cleanup(make_napari_viewer, qtbot):
    """Closing the viewer after a cleanup (e.g. by another plugin), once its widgets
    are deleted, does not clean up again (which would fail on the deleted widgets
    and leak the viewer)."""

    viewer = make_napari_viewer()
    m = _get_manager(viewer)
    m.show()
    m.show_controls()
    delete_and_cleanup(viewer)
    qtbot.wait(50)  # (the widgets are deleted)
    m.cleanup()  # (again: nothing to do)
    viewer.close()


def test_manager_leaves_window_until_shown(make_napari_viewer, qtbot):
    """Creating a manager (e.g. to set it up from another plugin) does not change the
    viewer window: the canvas is only moved into the ortho view layout when shown.
    """

    viewer = make_napari_viewer()
    central = viewer.window._qt_window.centralWidget()
    canvas = central.layout().itemAt(0).widget()

    m = _get_manager(viewer)
    assert central.layout().itemAt(0).widget() is canvas
    assert m._container is None

    m.show()
    assert central.layout().itemAt(0).widget() is m._container
    m.cleanup()
    assert central.layout().itemAt(0).widget() is canvas


def test_settings_reach_shown_views(make_napari_viewer, qtbot):
    """set_copy_layer and set_sync_filters called while the views are shown apply to
    layers added afterwards."""
    from napari.layers import Image

    viewer = make_napari_viewer()
    m = _get_manager(viewer)
    m.show()

    copied = []

    def copy_layer(layer, name=""):
        copied.append(layer.name)
        return Image(layer.data, name=layer.name)

    sync_filters = {Image: {"forward_exclude": {"opacity"}}}
    m.set_copy_layer(copy_layer)
    m.set_sync_filters(sync_filters)
    for widget in (m.right_widget, m.bottom_widget):
        assert widget.vm_container.copy_layer is copy_layer
        assert widget.vm_container.sync_filters is sync_filters

    viewer.add_image(np.zeros((5, 5, 5)), name="img")
    assert copied == ["img", "img"]

    m.cleanup()


def test_orthoview_manager(make_napari_viewer, qtbot):
    """Test initialization of the ortho view manager and its show/hide functions."""

    viewer = make_napari_viewer()
    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)
    assert isinstance(m.right_widget, OrthoViewWidget)
    hide_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: not m.is_shown(), timeout=1000)
    assert isinstance(m.right_widget, QWidget)
    m.cleanup()


def test_sync_camera(make_napari_viewer, qtbot):
    """Test synchronization of the camera events between the orthoviews."""

    viewer = make_napari_viewer()
    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)
    assert isinstance(m.right_widget, OrthoViewWidget)

    # Test camera syncing
    m.set_camera_sync(True)
    w = m.right_widget
    zoom_emitter = get_camera(m.viewer).events.zoom
    center_emitter = get_camera(m.viewer).events.center

    # Check if any (emitter, handler) in _connections has this emitter
    assert any(em == zoom_emitter for em, _ in w._connections)
    assert any(em == center_emitter for em, _ in w._connections)

    # Check if the connections are removed
    m.set_camera_sync(False)
    assert not any(em == zoom_emitter for em, _ in w._connections)
    assert not any(em == center_emitter for em, _ in w._connections)

    m.cleanup()


def test_sync_display(make_napari_viewer, qtbot):
    """Test syncing of grid nd ndisplay settings between viewer and orthoviews."""

    viewer = make_napari_viewer()
    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)
    assert isinstance(m.right_widget, OrthoViewWidget)

    m.set_display_mode_sync(True)
    w = m.right_widget

    grid = get_grid(m.viewer)
    grid_emitter = grid.events
    ndisplay_emitter = viewer.dims.events.ndisplay

    # Check if any (emitter, handler) in _connections has this emitter
    assert any(em == grid_emitter for em, _ in w._connections)
    assert any(em == ndisplay_emitter for em, _ in w._connections)

    # Check that grid enabling is synced
    grid.enabled = True
    qtbot.waitUntil(
        lambda: get_grid(w.vm_container.viewer_model).enabled is True,
        timeout=1000,
    )

    # Test syncing of the display mode
    viewer.dims.ndisplay = 3
    assert w.vm_container.viewer_model.dims.ndisplay == 3

    # Check if the connection is removed
    m.set_display_mode_sync(False)
    assert not any(em == grid_emitter for em, _ in w._connections)
    assert not any(em == ndisplay_emitter for em, _ in w._connections)

    m.cleanup()


def test_update_dims_order_with_4d_data(make_napari_viewer, qtbot):
    """Test that update_dims_order correctly updates the dimension order of the
    orthogonal views."""

    # Create viewer with 4D data (T, Z, Y, X)
    viewer = make_napari_viewer()
    data = np.random.rand(3, 10, 32, 32)  # T, Z, Y, X
    viewer.add_image(data, name="4D_data")

    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)

    assert isinstance(m.right_widget, OrthoViewWidget)
    assert isinstance(m.bottom_widget, OrthoViewWidget)

    # Initially, dims.order should be (0, 1, 2, 3) for T, Z, Y, X
    assert viewer.dims.order == (0, 1, 2, 3)

    # Test changing dimension order in the main viewer
    # Reorder to (1, 0, 2, 3) - swap T and Z
    viewer.dims.order = (1, 0, 2, 3)
    qtbot.wait(100)  # Allow time for event to propagate

    # Verify that dimension orders in orthogonal views are updated
    # Right widget uses order (-1, -2, -3), bottom uses (-2, -3, -1)
    assert m.right_widget.qt_viewer.dims.dims.order == (1, 3, 2, 0)
    assert m.bottom_widget.qt_viewer.dims.dims.order == (1, 2, 0, 3)

    m.cleanup()


def test_screenshot_main_view_only(make_napari_viewer, qtbot):
    """Test screenshot with only the main view."""
    viewer = make_napari_viewer()
    data = np.random.rand(32, 32, 32)
    viewer.add_image(data, name="test_data")

    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)

    # Get screenshot with only main view
    screenshot = m.screenshot(include_right=False, include_bottom=False)

    # Should be 2D array with RGBA channels
    assert screenshot.ndim == 3
    assert screenshot.shape[2] == 4
    assert screenshot.dtype == np.uint8
    # Height and width should match main viewer
    assert screenshot.shape[0] > 0
    assert screenshot.shape[1] > 0

    m.cleanup()


def test_screenshot_with_all_views(make_napari_viewer, qtbot):
    """Test screenshot with main, right, and bottom views."""
    viewer = make_napari_viewer()
    data = np.random.rand(32, 32, 32)
    viewer.add_image(data, name="test_data")

    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)

    # Get screenshot with all views
    screenshot = m.screenshot(include_right=True, include_bottom=True)

    assert screenshot.ndim == 3
    assert screenshot.shape[2] == 4
    assert screenshot.dtype == np.uint8
    # Should be larger than main view alone
    assert screenshot.shape[0] > 0
    assert screenshot.shape[1] > 0

    m.cleanup()


def test_screenshot_save_to_file(make_napari_viewer, qtbot):
    """Test saving screenshot to a file."""
    viewer = make_napari_viewer()
    data = np.random.rand(32, 32, 32)
    viewer.add_image(data, name="test_data")

    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)

    # Save screenshot to temporary file
    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = os.path.join(tmpdir, "test_screenshot.png")
        screenshot = m.screenshot(
            path=filepath, include_right=False, include_bottom=False
        )

        # Check that file was created
        assert os.path.exists(filepath)
        assert os.path.getsize(filepath) > 0

        # Check that returned array matches what would be saved
        assert screenshot.ndim == 3
        assert screenshot.shape[2] == 4

    m.cleanup()


def test_screenshot_with_different_view_combinations(
    make_napari_viewer, qtbot
):
    """Test screenshot with different combinations of views."""
    viewer = make_napari_viewer()
    data = np.random.rand(32, 32, 32)
    viewer.add_image(data, name="test_data")

    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)

    # Get screenshots with different view combinations
    main_only = m.screenshot(include_right=False, include_bottom=False)
    with_right = m.screenshot(include_right=True, include_bottom=False)
    with_bottom = m.screenshot(include_right=False, include_bottom=True)
    with_both = m.screenshot(include_right=True, include_bottom=True)

    # All should be valid
    for screenshot in [main_only, with_right, with_bottom, with_both]:
        assert screenshot.ndim == 3
        assert screenshot.shape[2] == 4
        assert screenshot.dtype == np.uint8

    # Incrementally larger screenshots
    assert (
        main_only.shape[0] * main_only.shape[1]
        < with_right.shape[0] * with_right.shape[1]
    )
    assert (
        main_only.shape[0] * main_only.shape[1]
        < with_bottom.shape[0] * with_bottom.shape[1]
    )
    assert (
        with_right.shape[0] * with_right.shape[1]
        < with_both.shape[0] * with_both.shape[1]
    )

    m.cleanup()


def test_screen_record_with_views(make_napari_viewer, qtbot):
    """Test screen recording with multiple views included."""
    viewer = make_napari_viewer()
    data = np.random.rand(3, 32, 32, 32)  # T, Z, Y, X
    viewer.add_image(data, name="test_data")

    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)

    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = os.path.join(tmpdir, "test_recording_views.avi")
        m.screen_record(
            path=filepath,
            axis=0,
            incl_right=True,
            incl_bottom=True,
            fps=7,
        )

        # Check that file was created
        assert os.path.exists(filepath)
        assert os.path.getsize(filepath) > 0

    m.cleanup()


def test_screen_record_slice_range(make_napari_viewer, qtbot):
    """Only the slices within the requested range are recorded."""
    viewer = make_napari_viewer()
    data = np.random.rand(10, 32, 32, 32)  # T, Z, Y, X
    viewer.add_image(data, name="test_data")

    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)

    # the slider spans the full extent of the moving axis by default
    recorder = m.screen_recorder_widget
    assert recorder.moving_axis.currentText() == "0"
    assert tuple(recorder.slice_range.value()) == (0, 9)

    with (
        tempfile.TemporaryDirectory() as tmpdir,
        patch.object(m, "write_avi") as mock_write_avi,
    ):
        filepath = os.path.join(tmpdir, "test_recording_range.avi")
        m.screen_record(
            path=filepath, axis=0, first_slice=3, last_slice=6, fps=7
        )

        imgs, out_path, fps, incl_timestamp, start, step, suffix = (
            mock_write_avi.call_args.args
        )
        assert len(imgs) == 4  # slices 3, 4, 5 and 6
        assert out_path == filepath

    # out of bounds values are clipped to the available slices
    with (
        tempfile.TemporaryDirectory() as tmpdir,
        patch.object(m, "write_avi") as mock_write_avi,
    ):
        filepath = os.path.join(tmpdir, "test_recording_clipped.avi")
        m.screen_record(
            path=filepath, axis=0, first_slice=-5, last_slice=100, fps=7
        )

        assert len(mock_write_avi.call_args.args[0]) == 10

    m.cleanup()


def test_write_avi_timestamps(make_napari_viewer):
    """Timestamps start at the given start value and follow the recorded slices."""
    viewer = make_napari_viewer()
    m = _get_manager(viewer)

    imgs = [
        np.zeros((32, 32, 4), dtype=np.uint8),
        np.zeros((32, 32, 4), dtype=np.uint8),
    ]

    with (
        tempfile.TemporaryDirectory() as tmpdir,
        patch(
            "napari_orthogonal_views.ortho_view_manager.cv2.putText"
        ) as mock_put_text,
    ):
        m.write_avi(
            imgs,
            os.path.join(tmpdir, "timestamps.avi"),
            incl_timestamp=True,
            start=10,
            step=0.5,
            suffix="min",
        )

        timestamps = [call.args[1] for call in mock_put_text.call_args_list]
        assert timestamps == ["10.00 min", "10.50 min"]


def test_show_axes(make_napari_viewer, qtbot):
    """The axes of the main viewer and of both orthoviews follow the checkbox.

    On napari >= 0.8 they are pinned to the top left corner of the canvas, so they stay
    in view when zooming in or panning; older versions only have the axes drawn at the
    world origin.
    """

    viewer = make_napari_viewer()
    viewer.add_image(np.random.rand(32, 64, 64))

    m = _get_manager(viewer)
    show_orthogonal_views(viewer)
    qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)

    viewer_models = [
        viewer,
        m.right_widget.vm_container.viewer_model,
        m.bottom_widget.vm_container.viewer_model,
    ]

    m.set_axes(True)
    for view_model in viewer_models:
        assert axes_visible(view_model)
        if HAS_FLOATING_AXES:
            assert get_axes(view_model).position == AXES_POSITION

    m.set_axes(False)
    for view_model in viewer_models:
        assert not axes_visible(view_model)

    m.cleanup()


class TestAxisLabels:
    """The orthogonal views share the main viewer's axis labels.

    Labels used to be hardcoded to a suffix of ("c","t","z","y","x") and written
    onto the main viewer, which mislabelled any viewer that was not exactly that
    shape and overwrote whatever the user or a plugin had set. Now nothing is
    invented, and a rename can start on either side: the views put different axes
    on their sliders, so for some axes an ortho slider is the only place the user
    can reach the label at all.
    """

    def _shown(self, viewer, qtbot, shape=(3, 10, 32, 32)):
        viewer.add_image(np.random.rand(*shape), name="data")
        m = _get_manager(viewer)
        show_orthogonal_views(viewer)
        qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)
        return m

    def test_labels_are_shared_not_invented(self, make_napari_viewer, qtbot):
        """A (c, t, y, x) stack used to come out labelled ("t","z","y","x"), so the
        channel was called "t" and time was called "z"."""

        viewer = make_napari_viewer()
        # the labels are set after the data, or there are not yet as many axes to
        # name as the stack will bring, and napari pads the front with defaults
        viewer.add_image(np.random.rand(2, 3, 32, 32), name="data")
        viewer.dims.axis_labels = ("c", "t", "y", "x")

        m = _get_manager(viewer)
        show_orthogonal_views(viewer)
        qtbot.waitUntil(lambda: m.is_shown(), timeout=1000)

        # showing the views leaves the main viewer's labels alone
        assert tuple(viewer.dims.axis_labels) == ("c", "t", "y", "x")
        for widget in (m.right_widget, m.bottom_widget):
            model = widget.vm_container.viewer_model
            assert tuple(model.dims.axis_labels) == ("c", "t", "y", "x")

        m.cleanup()

    def test_renames_sync_in_both_directions_without_echoing(
        self, make_napari_viewer, qtbot
    ):
        viewer = make_napari_viewer()
        m = self._shown(viewer, qtbot)
        viewer.dims.axis_labels = ("t", "z", "y", "x")
        qtbot.wait(50)
        right = m.right_widget.vm_container.viewer_model
        bottom = m.bottom_widget.vm_container.viewer_model

        emitted = []
        viewer.dims.events.axis_labels.connect(
            lambda event: emitted.append(tuple(viewer.dims.axis_labels))
        )

        # a rename made on an ortho view reaches the main viewer, and through it
        # the sibling view
        right.dims.set_axis_label(1, "depth")
        qtbot.wait(50)
        assert viewer.dims.axis_labels[1] == "depth"
        assert bottom.dims.axis_labels[1] == "depth"

        # each direction answers the other, so the sync settles rather than bounces
        assert len(emitted) == 1

        # and it works from the main viewer and the other view too
        viewer.dims.set_axis_label(0, "frame")
        qtbot.wait(50)
        bottom.dims.set_axis_label(3, "col")
        qtbot.wait(50)

        expected = ("frame", "depth", "y", "col")
        for model in (viewer, right, bottom):
            assert tuple(model.dims.axis_labels) == expected

        m.cleanup()

    def test_labels_survive_a_roll_and_a_new_layer(
        self, make_napari_viewer, qtbot
    ):
        """Labels are indexed by world axis, so a roll must not shuffle them, and
        growing ndim prepends so the named axes keep the tail. Adding a layer also
        re-runs the dims setup, which must not undo a rename by pushing stale
        labels back out."""

        viewer = make_napari_viewer()
        m = self._shown(viewer, qtbot)
        viewer.dims.axis_labels = ("t", "z", "y", "x")
        qtbot.wait(50)
        right = m.right_widget.vm_container.viewer_model

        right.dims.set_axis_label(1, "depth")
        qtbot.wait(50)

        viewer.dims.roll()
        qtbot.wait(50)
        assert tuple(viewer.dims.axis_labels) == ("t", "depth", "y", "x")
        assert tuple(right.dims.axis_labels) == ("t", "depth", "y", "x")

        viewer.add_image(np.random.rand(2, 3, 10, 32, 32), name="channels")
        qtbot.wait(50)
        assert tuple(viewer.dims.axis_labels)[1:] == ("t", "depth", "y", "x")
        assert tuple(right.dims.axis_labels) == tuple(viewer.dims.axis_labels)

        m.cleanup()
