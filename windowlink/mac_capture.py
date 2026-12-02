"""Use ScreenCaptureKit streams for fresh, in-memory window frames."""
import threading
import time
from functools import lru_cache

import CoreMedia as cm
import objc
import Quartz as q
import ScreenCaptureKit as sc
from AppKit import NSRunningApplication
from Foundation import NSMutableData, NSObject

from . import TARGET_FPS, mac_background, video as video_codec


_IME_SERVICES = {"com.apple.TextInputUI", "com.apple.TextInputMenuAgent"}


def is_input_method_process(pid):
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    bundle = (app.bundleIdentifier() or "") if app else ""
    return bundle.startswith("com.apple.inputmethod.") or bundle in _IME_SERVICES


def is_candidate_panel(row, owner):
    title = (row.get("kCGWindowName") or "").casefold()
    named_candidate = any(word in title for word in ("candidate", "候选", "候選"))
    layer = row["kCGWindowLayer"]
    if row["kCGWindowOwnerPID"] == owner:
        return layer == 102 or (layer > 0 and named_candidate)
    if layer <= 0 or (layer < q.kCGPopUpMenuWindowLevel and not named_candidate):
        return False
    return is_input_method_process(row["kCGWindowOwnerPID"])


def matches_input_method_window(row, all_windows, owner):
    # AppKit can display an IME window in the client's process at layer 20.
    # The input method retains a matching, offscreen window at the same bounds.
    bounds = row["kCGWindowBounds"]
    layer = row["kCGWindowLayer"]
    return any(other["kCGWindowOwnerPID"] != owner
               and not other.get("kCGWindowIsOnscreen")
               and other["kCGWindowLayer"] == layer
               and other["kCGWindowBounds"] == bounds
               and is_input_method_process(other["kCGWindowOwnerPID"])
               for other in all_windows)


def panel_is_near(panel, window):
    x, y, width, height = (panel[key] for key in ("X", "Y", "Width", "Height"))
    return (24 <= width <= 1200 and 12 <= height <= 600
            and x + width >= window["X"] - 60
            and x <= window["X"] + window["Width"] + 60
            and y + height >= window["Y"] - 90
            and y <= window["Y"] + window["Height"] + 90)


def has_visible_pixels(image):
    if image is None or q.CGImageGetWidth(image) < 2 or q.CGImageGetHeight(image) < 2:
        return False
    alpha = q.CGImageGetAlphaInfo(image)
    if q.CGImageGetBitsPerPixel(image) != 32 or alpha not in (
            q.kCGImageAlphaFirst, q.kCGImageAlphaLast,
            q.kCGImageAlphaPremultipliedFirst, q.kCGImageAlphaPremultipliedLast):
        return True
    first = alpha in (q.kCGImageAlphaFirst, q.kCGImageAlphaPremultipliedFirst)
    little_endian = q.CGImageGetBitmapInfo(image) & q.kCGBitmapByteOrderMask == q.kCGBitmapByteOrder32Little
    offset = 0 if first != little_endian else 3
    data = q.CGDataProviderCopyData(q.CGImageGetDataProvider(image))
    return data is not None and bool(bytes(data)[offset::4].strip(b"\0"))


def window_rect(info):
    bounds = info["kCGWindowBounds"]
    return q.CGRectMake(bounds["X"], bounds["Y"], bounds["Width"], bounds["Height"])


def wait_for_image(start, timeout=2):
    ready = threading.Event()
    result = []

    def completed(value, error):
        result.extend((value, error))
        ready.set()

    start(completed)
    if not ready.wait(timeout):
        raise TimeoutError("Mac 窗口采集超时")
    if result[1] or result[0] is None:
        raise OSError(str(result[1] or "窗口暂不可采集"))
    return result[0]


@lru_cache(maxsize=16)
def window_filter(window, owner):
    content = wait_for_image(
        lambda callback: sc.SCShareableContent
        .getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            True, False, callback))
    for entry in content.windows():
        app = entry.owningApplication()
        if entry.windowID() == window and app and app.processID() == owner:
            return sc.SCContentFilter.alloc().initWithDesktopIndependentWindow_(entry)
    raise ValueError("窗口已关闭或暂不可采集")


class FrameOutput(NSObject, protocols=[objc.protocolNamed("SCStreamOutput")]):
    def stream_didOutputSampleBuffer_ofType_(self, stream, sample, kind):
        with objc.autorelease_pool():
            if kind != sc.SCStreamOutputTypeScreen:
                return
            attachments = cm.CMSampleBufferGetSampleAttachmentsArray(sample, False)
            if attachments:
                status = attachments[0].get(sc.SCStreamFrameInfoStatus)
                if status not in (None, sc.SCFrameStatusComplete, sc.SCFrameStatusStarted):
                    return
            # CIImage retains the buffer while a request encodes it. Keep only the latest.
            pixels = cm.CMSampleBufferGetImageBuffer(sample)
            if pixels is not None:
                self.latest = q.CIImage.imageWithCVPixelBuffer_(pixels), pixels
                self.ready.set()


class FrameStream:
    def __init__(self, target, config):
        self.output = FrameOutput.alloc().init()
        self.output.ready = threading.Event()
        self.output.latest = None
        self.stream = sc.SCStream.alloc().initWithFilter_configuration_delegate_(target, config, None)
        added, error = self.stream.addStreamOutput_type_sampleHandlerQueue_error_(
            self.output, sc.SCStreamOutputTypeScreen, None, None)
        if not added:
            raise OSError(str(error))
        self.last_request = time.monotonic()
        self.error = None
        self.stream.startCaptureWithCompletionHandler_(self.started)

    def started(self, error):
        if error is not None:
            self.error = error
            self.output.ready.set()

    def latest(self, timeout=0.8):
        self.last_request = time.monotonic()
        if not self.output.ready.wait(timeout) or self.error is not None:
            raise OSError(f"持续采集不可用 · {self.error or '未收到画面'}")
        return self.output.latest

    def close(self):
        output = self.output
        # Hold the Python callback target until ScreenCaptureKit stops dispatching to it.
        stopped = threading.Event()

        def completed(error):
            output.ready.set()
            stopped.set()

        self.stream.stopCaptureWithCompletionHandler_(completed)
        return stopped


class WindowCapture:
    def __init__(self):
        self.lock = threading.Lock()
        self.streams = {}
        self.encoded = {}
        self.capture_failures = {}
        self.context = None
        self.srgb = None

    def reap(self):
        # The capture thread owns the cache. UI maintenance skips a busy capture.
        if not self.lock.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            for key, stream in list(self.streams.items()):
                if now - stream.last_request > 6:
                    stream.close()
                    del self.streams[key]
                    self.encoded.pop(key, None)
            self.capture_failures = {
                key: expires for key, expires in self.capture_failures.items() if expires > now
            }
        finally:
            self.lock.release()

    def close(self):
        with self.lock:
            stopped = [stream.close() for stream in self.streams.values()]
            self.streams.clear()
            self.encoded.clear()
        deadline = time.monotonic() + 1
        for done in stopped:
            done.wait(max(0, deadline - time.monotonic()))

    def image(self, info, max_width, max_height, nv12=False):
        number, owner = info["kCGWindowNumber"], info["kCGWindowOwnerPID"]
        target = window_filter(number, owner)
        bounds = info["kCGWindowBounds"]
        w, h = bounds["Width"], bounds["Height"]
        if w <= 0 or h <= 0:
            raise ValueError("窗口尺寸无效")
        scale = min(target.pointPixelScale(), max_width / w, max_height / h)
        width, height = max(1, round(w * scale)), max(1, round(h * scale))
        if nv12:
            width, height = (width + 1) & ~1, (height + 1) & ~1
        key = number, owner, width, height, nv12
        stream = self.streams.get(key)
        if stream:
            try:
                return key, stream.latest()
            except OSError:
                stream.close()
                del self.streams[key]
                self.capture_failures[key] = time.monotonic() + 3
        config = sc.SCStreamConfiguration.new()
        config.setWidth_(width)
        config.setHeight_(height)
        config.setShowsCursor_(False)
        config.setIgnoreShadowsSingleWindow_(True)
        config.setMinimumFrameInterval_(cm.CMTimeMake(1, TARGET_FPS))
        config.setQueueDepth_(3)
        if nv12:
            config.setPixelFormat_(q.kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange)
            config.setColorMatrix_(q.kCVImageBufferYCbCrMatrix_ITU_R_601_4)
        for previous in list(self.streams):
            if (previous[:2] == key[:2] and previous[-1] == nv12) or len(self.streams) >= 16:
                self.streams.pop(previous).close()
                self.encoded.pop(previous, None)
        if time.monotonic() >= self.capture_failures.get(key, 0):
            try:
                stream = FrameStream(target, config)
                self.streams[key] = stream
                return key, stream.latest()
            except OSError:
                stream = self.streams.pop(key, None)
                if stream:
                    stream.close()
                self.capture_failures[key] = time.monotonic() + 3
        if nv12:
            return self.image(info, max_width, max_height)
        image = wait_for_image(lambda callback: sc.SCScreenshotManager
                               .captureImageWithFilter_configuration_completionHandler_(
                                   target, config, callback))
        return key, (q.CIImage.imageWithCGImage_(image), None)

    def candidate(self, info):
        owner = info["kCGWindowOwnerPID"]
        number = info["kCGWindowNumber"]
        rows = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly, 0) or []
        region = info["kCGWindowBounds"]
        all_windows = None
        for row in rows:
            if row["kCGWindowNumber"] == number or row.get("kCGWindowAlpha", 1) <= 0:
                continue
            if not panel_is_near(row["kCGWindowBounds"], region):
                continue
            if not is_candidate_panel(row, owner):
                if (row["kCGWindowOwnerPID"] != owner or row["kCGWindowLayer"] != 20
                        or row.get("kCGWindowName")):
                    continue
                if all_windows is None:
                    all_windows = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionAll, 0) or []
                if not matches_input_method_window(row, all_windows, owner):
                    continue
            if mac_background.focused_window(owner, rows) == number:
                return row
        return None

    def panel_image(self, overlay, info):
        panel = self.composited_panel(overlay, info)
        if panel is not None:
            return panel
        number = overlay["kCGWindowNumber"]
        legacy = getattr(q, "CGWindowListCreateImage", None)
        screenshot = legacy(q.CGRectNull, q.kCGWindowListOptionIncludingWindow, number,
                            q.kCGWindowImageBoundsIgnoreFraming) if legacy else None
        if has_visible_pixels(screenshot):
            return q.CIImage.imageWithCGImage_(screenshot)

        try:
            _, (panel, _) = self.image(overlay, 1200, 600)
            return panel
        except (OSError, ValueError):
            return None

    def composited_panel(self, overlay, info):
        region = window_rect(overlay)
        if not q.CGRectContainsRect(window_rect(info), region):
            return None
        owners = {row["kCGWindowNumber"]: row["kCGWindowOwnerPID"] for row in (info, overlay)}
        key = ("candidate", *owners.items(), region.origin.x, region.origin.y,
               region.size.width, region.size.height)
        stream = self.streams.get(key)
        if stream is not None:
            try:
                return stream.latest(0.18)[0]
            except OSError:
                self.streams.pop(key).close()
                self.capture_failures[key] = time.monotonic() + 3
                return None
        if time.monotonic() < self.capture_failures.get(key, 0):
            return None
        try:
            content = wait_for_image(
                lambda cb: sc.SCShareableContent
                .getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(True, True, cb),
                0.18)
            selected = [entry for entry in content.windows() if entry.windowID() in owners
                        and entry.owningApplication() and entry.owningApplication().processID() == owners[entry.windowID()]]
            display = next((entry for entry in content.displays() if q.CGRectContainsRect(entry.frame(), region)), None)
            if len(selected) != len(owners) or display is None:
                raise ValueError("候选窗暂不可合成")
            # WindowServer resolves the translucent material against the shared window.
            # Limit the display filter to those two window IDs.
            target = sc.SCContentFilter.alloc().initWithDisplay_includingWindows_(display, selected)
            config = sc.SCStreamConfiguration.new()
            origin = display.frame().origin
            config.setSourceRect_(q.CGRectMake(region.origin.x - origin.x, region.origin.y - origin.y,
                                               region.size.width, region.size.height))
            scale = target.pointPixelScale()
            config.setWidth_(round(region.size.width * scale))
            config.setHeight_(round(region.size.height * scale))
            config.setShowsCursor_(False)
            if hasattr(config, "setIncludeChildWindows_"):
                config.setIncludeChildWindows_(False)
            config.setMinimumFrameInterval_(cm.CMTimeMake(1, TARGET_FPS))
            config.setQueueDepth_(3)
            for previous in list(self.streams):
                if previous[:2] == key[:2] or len(self.streams) >= 16:
                    self.streams.pop(previous).close()
                    self.encoded.pop(previous, None)
            stream = FrameStream(target, config)
            self.streams[key] = stream
            return stream.latest(0.18)[0]
        except (OSError, ValueError, objc.error):
            stream = self.streams.pop(key, None)
            if stream is not None:
                stream.close()
            self.capture_failures[key] = time.monotonic() + 3
            return None

    def capture(self, info, *, video=False, nv12=False):
        with self.lock, objc.autorelease_pool():
            key, (image, pixels) = self.image(info, video_codec.MAX_WIDTH, video_codec.MAX_HEIGHT, nv12)
            overlay = self.candidate(info)
            panel = self.panel_image(overlay, info) if overlay else None
            geometry = None
            if panel is not None:
                rect = overlay["kCGWindowBounds"]
                geometry = tuple(rect[axis] for axis in ("X", "Y", "Width", "Height"))
            cached = self.encoded.get(key)
            if not cached or cached[0] is not image or cached[1] is not panel or cached[2] != geometry:
                cached = image, panel, geometry, {}
            outputs = cached[3]
            if video in outputs:
                return outputs[video]
            composed = image
            if panel is not None:
                canvas = image.extent().size
                base = info["kCGWindowBounds"]
                pos = overlay["kCGWindowBounds"]
                scale_x, scale_y = canvas.width / base["Width"], canvas.height / base["Height"]
                width = min(canvas.width, pos["Width"] * scale_x)
                height = min(canvas.height, pos["Height"] * scale_y)
                left = max(0, min((pos["X"] - base["X"]) * scale_x, canvas.width - width))
                top = max(0, min((pos["Y"] - base["Y"]) * scale_y, canvas.height - height))
                extent = panel.extent().size
                transform = q.CGAffineTransformMake(width / extent.width, 0, 0,
                                                    height / extent.height, left,
                                                    canvas.height - top - height)
                composed = panel.imageByApplyingTransform_(transform).imageByCompositingOverImage_(image)
            if self.context is None:
                self.context = q.CIContext.contextWithOptions_(None)
            extent = image.extent()
            if nv12 and panel is None and pixels is not None:
                payload = self.nv12_frame(pixels)
            else:
                payload = self.video_frame(composed, extent) if video else self.jpeg_frame(composed, extent)
            if key in self.streams:
                outputs[video] = payload
                self.encoded[key] = cached
            return payload

    @staticmethod
    def nv12_frame(pixels):
        if q.CVPixelBufferGetPixelFormatType(pixels) != q.kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange:
            raise video_codec.VideoCodecError("ScreenCaptureKit 未返回 NV12")
        width, height = q.CVPixelBufferGetWidth(pixels), q.CVPixelBufferGetHeight(pixels)
        flags = q.kCVPixelBufferLock_ReadOnly
        if q.CVPixelBufferLockBaseAddress(pixels, flags) != 0:
            raise video_codec.VideoCodecError("无法读取 ScreenCaptureKit NV12 画面")
        try:
            frame = video_codec.av.VideoFrame(width, height, "nv12")
            for index, target in enumerate(frame.planes):
                stride = q.CVPixelBufferGetBytesPerRowOfPlane(pixels, index)
                height = q.CVPixelBufferGetHeightOfPlane(pixels, index)
                source = q.CVPixelBufferGetBaseAddressOfPlane(pixels, index).as_buffer(stride * height)
                if stride == target.line_size:
                    target.update(source)
                else:
                    output = memoryview(target)
                    for row in range(height):
                        start = row * target.line_size
                        output[start:start + width] = source[row * stride:row * stride + width]
            return frame
        finally:
            q.CVPixelBufferUnlockBaseAddress(pixels, flags)

    def video_frame(self, image, extent):
        # Render directly to the encoder's packed BGR buffer and keep full chroma.
        if self.srgb is None:
            self.srgb = q.CGColorSpaceCreateWithName(q.kCGColorSpaceSRGB)
        try:
            frame = video_codec.av.VideoFrame(int(extent.size.width), int(extent.size.height), "bgr0")
            plane = frame.planes[0]
            self.context.render_toBitmap_rowBytes_bounds_format_colorSpace_(
                image, memoryview(plane), plane.line_size, extent, q.kCIFormatBGRA8, self.srgb)
            return frame
        except (TypeError, ValueError, objc.error, video_codec.av.FFmpegError) as error:
            raise video_codec.VideoCodecError("Mac 窗口像素转换失败") from error

    def jpeg_frame(self, image, extent):
        rendered = self.context.createCGImage_fromRect_(image, extent)
        if rendered is None:
            raise OSError("Mac 窗口画面转换失败")
        data = NSMutableData.data()
        encoder = q.CGImageDestinationCreateWithData(data, "public.jpeg", 1, None)
        q.CGImageDestinationAddImage(encoder, rendered, {q.kCGImageDestinationLossyCompressionQuality: 0.88})
        if not q.CGImageDestinationFinalize(encoder):
            raise OSError("Mac 窗口 JPEG 编码失败")
        return bytes(data)


capture_session = WindowCapture()
