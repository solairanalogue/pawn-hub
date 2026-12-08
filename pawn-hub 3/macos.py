"""macOS-only pieces: screen capture that looks *under* our arrow layer,
a click-through see-through window, and a global keyboard shortcut.

Everything falls back quietly when PyObjC isn't available.
"""
import numpy as np

try:
    import Quartz
    import AppKit
    HAVE_MAC = True
except ImportError:   # not on a Mac, or pyobjc missing
    Quartz = AppKit = None
    HAVE_MAC = False

try:
    import mss
except ImportError:
    mss = None

OPTION_FLAG = 1 << 19       # NSEventModifierFlagOption
COMMAND_CTRL = (1 << 20) | (1 << 18)
KEYDOWN_MASK = 1 << 10      # NSEventMaskKeyDown
SPACE_KEY = 49


class ScreenCapture:
    def __init__(self):
        self.below_window = 0   # window number of our arrow layer, when it's showing
        self._mss = None

    def screen_rect(self):
        """Main display (x, y, w, h) in points."""
        if HAVE_MAC:
            b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
            return int(b.origin.x), int(b.origin.y), int(b.size.width), int(b.size.height)
        mon = self._grabber().monitors[1]
        return mon["left"], mon["top"], mon["width"], mon["height"]

    def grab(self, x, y, w, h):
        """RGB numpy array of a screen area given in points (may be 2x on Retina)."""
        if HAVE_MAC:
            if self.below_window:
                opt, wid = Quartz.kCGWindowListOptionOnScreenBelowWindow, self.below_window
            else:
                opt, wid = Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID
            img = Quartz.CGWindowListCreateImage(Quartz.CGRectMake(x, y, w, h), opt, wid,
                                                 Quartz.kCGWindowImageDefault)
            if img is None:
                raise PermissionError("Screen capture failed. Allow screen recording for Terminal.")
            width, height = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
            bpr = Quartz.CGImageGetBytesPerRow(img)
            data = Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(img))
            arr = np.frombuffer(data, dtype=np.uint8).reshape(height, bpr)[:, :width * 4]
            return arr.reshape(height, width, 4)[..., [2, 1, 0]]
        shot = self._grabber().grab({"left": x, "top": y, "width": w, "height": h})
        return np.asarray(shot)[..., [2, 1, 0]]

    def _grabber(self):
        if self._mss is None:
            self._mss = mss.mss()
        return self._mss


def ns_window(title):
    """Find the Cocoa window behind a Tk window by its title."""
    if not HAVE_MAC:
        return None
    for w in AppKit.NSApplication.sharedApplication().windows():
        if str(w.title()) == title:
            return w
    return None


def make_click_through(title):
    """Clicks pass through, floats above the browser on every Space,
    and never appears in screenshots. Returns its window number."""
    w = ns_window(title)
    if w is None:
        return 0
    w.setIgnoresMouseEvents_(True)
    w.setOpaque_(False)
    w.setHasShadow_(False)
    w.setLevel_(25)                     # NSStatusWindowLevel
    w.setCollectionBehavior_((1 << 0) | (1 << 4) | (1 << 8))  # all Spaces, stationary, full-screen
    try:
        w.setSharingType_(0)            # NSWindowSharingNone
    except Exception:  # noqa: BLE001
        pass
    return int(w.windowNumber())


def accessibility_ok(prompt=True):
    """Global shortcuts need Accessibility permission for Terminal."""
    if not HAVE_MAC:
        return False
    try:
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: prompt}))
    except Exception:  # noqa: BLE001
        return False


def add_hotkey(callback):
    """Call `callback` on Option+Space while any app is in front."""
    if not HAVE_MAC:
        return None

    def handler(event):
        flags = event.modifierFlags()
        if event.keyCode() == SPACE_KEY and flags & OPTION_FLAG and not flags & COMMAND_CTRL:
            callback()

    return AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(KEYDOWN_MASK, handler)
