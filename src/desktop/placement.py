"""Fixed-size windows and in-app work-area zones, in physical pixels."""

from core.appearance import WINDOW_SIZES

# Column, column span, column count, row, row count. Use common grid edges
# for adjacent cells so an odd resolution never drops or overlaps a pixel.
ZONES = {
    "left": (0, 1, 2, 0, 1), "right": (1, 1, 2, 0, 1),
    "leftThird": (0, 1, 3, 0, 1), "middleThird": (1, 1, 3, 0, 1),
    "rightThird": (2, 1, 3, 0, 1),
    "leftWide": (0, 2, 3, 0, 1), "rightWide": (1, 2, 3, 0, 1),
    "topLeft": (0, 1, 2, 0, 2), "topRight": (1, 1, 2, 0, 2),
    "bottomLeft": (0, 1, 2, 1, 2), "bottomRight": (1, 1, 2, 1, 2),
}


def bounds(area, dpi, size, position=None, zone="none"):
    left, top, width, height = area
    scale = dpi / 96
    if zone != "none":
        if not isinstance(zone, str) or zone not in ZONES:
            raise ValueError("未知的内置分区。")
        column, span, columns, row, rows = ZONES[zone]
        x, y = width * column // columns, height * row // rows
        w, h = width * (column + span) // columns - x, height * (row + 1) // rows - y
        # Allow extra vertical compression only where two panes fit.
        if w < 380 * scale or h < (340 if w >= 620 * scale else 400) * scale:
            raise ValueError("此分区过小。请改用较大分区或恢复预设窗口。")
        return left + x, top + y, w, h
    w, h = WINDOW_SIZES[size]
    w, h = min(round(w * scale), width), min(round(h * scale), height)
    x, y = position or (left + (width - w) // 2, top + (height - h) // 2)
    return (max(left, min(x, left + width - w)),
            max(top, min(y, top + height - h)), w, h)


class Placement:
    """All geometry reads and writes run on the Windows Forms thread."""

    def __init__(self, window, prefs, preference_lock):
        self.window = window
        self.lock = preference_lock
        self.size = prefs.get("WindowSize", "Standard")
        self.position = prefs.get("Position")
        self.zone = "none"
        self.installed = False

    def _area(self):
        from System.Windows.Forms import Screen
        area = Screen.FromControl(self.form).WorkingArea
        return area.Left, area.Top, area.Width, area.Height

    def _apply(self, size, zone, position):
        from System.Windows.Forms import FormWindowState
        if self.form.WindowState != FormWindowState.Normal:
            return
        area = self._area()
        rect = bounds(area, self.form.DeviceDpi, size, position, zone)
        if self.zone == "none" and zone != "none":
            self.position = [self.form.Left, self.form.Top]
        self.form.SetBounds(*rect)
        self.size, self.zone = size, zone

    def change(self, *, size=None, zone="none"):
        from System import Action
        failed = []

        def apply():
            try:
                position = self.position if self.zone != "none" else [self.form.Left, self.form.Top]
                self._apply(size or self.size, zone, position)
            except ValueError as error:
                failed.append(error)

        self.window.native.Invoke(Action(apply))
        if failed:
            raise failed[0]
        return self.zone

    def _fit(self):
        if self.form.IsDisposed or not self.form.Visible:
            return
        try:
            self._apply(self.size, self.zone, self.position)
        except ValueError:
            # Display removal, DPI or taskbar change invalidated this zone.
            self._apply(self.size, "none", self.position)

    def _display_changed(self, *args):
        from System import Action
        if not self.form.IsDisposed and self.form.IsHandleCreated:
            self.form.BeginInvoke(Action(self._fit))

    def _moved(self, *args):
        from core import appearance
        from System.Windows.Forms import FormWindowState
        if self.form.WindowState != FormWindowState.Normal:
            return
        if self.zone == "none":
            self.position = [self.form.Left, self.form.Top]
        self._fit()
        if self.zone != "none" or not self.lock.acquire(blocking=False):
            return
        try:
            self.position = [self.form.Left, self.form.Top]
            prefs = appearance.read_appearance()
            appearance.save_appearance(prefs["Mode"], prefs["Accent"], position=self.position)
        except (OSError, ValueError):
            pass  # Position is optional; do not block closing or moving.
        finally:
            self.lock.release()

    def install(self):
        from System import Action
        self.form = self.window.native
        self.form.Invoke(Action(self._install))

    def _install(self):
        if self.installed or self.form.IsDisposed:
            return
        from System.Drawing import Point
        from System.Windows.Forms import Screen
        from Microsoft.Win32 import SystemEvents
        self.installed = True
        if self.position:
            point = Point(*self.position)
            if any(screen.WorkingArea.Contains(point) for screen in Screen.AllScreens):
                self.form.Location = point
            else:
                self.position = None
        self._fit()
        self.form.ResizeEnd += self._moved
        self.form.DpiChanged += self._display_changed
        self.form.VisibleChanged += self._display_changed
        SystemEvents.DisplaySettingsChanged += self._display_changed
        SystemEvents.UserPreferenceChanged += self._display_changed
        self.form.FormClosed += self._closed

    def _closed(self, *args):
        from Microsoft.Win32 import SystemEvents
        SystemEvents.DisplaySettingsChanged -= self._display_changed
        SystemEvents.UserPreferenceChanged -= self._display_changed
