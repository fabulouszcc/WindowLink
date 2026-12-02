"""Low-latency video encoders for the window frame transport."""
import sys
from fractions import Fraction
from functools import lru_cache
from secrets import token_hex

from . import TARGET_FPS
from .frame_encoding import MAX_FRAME_BYTES

try:
    import av
except (ImportError, OSError):
    av = None


VIDEO_MODE = "h264-rgb-v1"
VIDEO_TYPE = "video/h264"
HEVC_TYPE = "video/h265"
KEYFRAME_HEADER = "X-WindowLink-Keyframe"
ENCODER_HEADER = "X-WindowLink-Encoder"
HARDWARE_HEADER = "X-WindowLink-Hardware"
DECODE_HEADER = "X-WindowLink-Hardware-Decode"
MAX_WIDTH, MAX_HEIGHT = 1920, 1200
SOFTWARE = "libx264rgb"
VIDEOTOOLBOX = "h264_videotoolbox"
NVENC = "hevc_nvenc"
NVENC_AVC = "h264_nvenc"
NVENC_HEVC = "hevc_nvenc_420"
LABELS = {SOFTWARE: "H.264 RGB 4:4:4", VIDEOTOOLBOX: "H.264 4:2:0 · VideoToolbox",
          NVENC: "HEVC 4:4:4 · NVENC", NVENC_AVC: "H.264 4:2:0 · NVENC", NVENC_HEVC: "HEVC 4:2:0 · NVENC"}
HEVC = {NVENC, NVENC_HEVC}
HARDWARE_420 = {VIDEOTOOLBOX: "h264", NVENC_AVC: "h264", NVENC_HEVC: "hevc"}


class VideoCodecError(ValueError):
    pass


@lru_cache(maxsize=12)
def supports_codec(mode, codec=None):
    if av is None:
        return False
    try:
        av.Codec(codec or (SOFTWARE if mode == "w" else "h264"), mode)
    except (ValueError, av.FFmpegError):
        return False
    return True


@lru_cache(maxsize=2)
def hardware_decoder(codec):
    if not supports_codec("r", codec):
        return None
    devices = {"darwin": ("videotoolbox",), "win32": ("d3d11va", "cuda", "dxva2")}.get(sys.platform, ())
    available = {config.device_type.name for config in av.Codec(codec, "r").hardware_configs if config.is_supported}
    for device in devices:
        if device in available:
            try:
                from av.codec.hwaccel import HWAccel
                probe = av.CodecContext.create(codec, "r", hwaccel=HWAccel(device, allow_software_fallback=False))
                probe.open()
                if probe.is_hwaccel:
                    return device
            except (ImportError, ValueError, av.FFmpegError):
                continue
    return None


class Encoder:
    def __init__(self, hardware=False, profiles=()):
        choices = {"darwin": {"h264": VIDEOTOOLBOX},
                   "win32": {"h264": NVENC_AVC, "hevc": NVENC_HEVC}}.get(sys.platform, {})
        preferred = (choices.get(profile) for profile in profiles)
        self.encoder = next((name for name in preferred if name and supports_codec("w", self.impl(name))), SOFTWARE)
        if not profiles and hardware:
            native = {"darwin": VIDEOTOOLBOX, "win32": NVENC}.get(sys.platform)
            if native and supports_codec("w", native):
                self.encoder = native
        self.negotiated = bool(profiles)
        self.tag = ""
        self.context = None
        self.previous = None

    @staticmethod
    def impl(encoder):
        return NVENC if encoder == NVENC_HEVC else encoder

    def start(self, width, height, pixel_format):
        context = av.CodecContext.create(self.impl(self.encoder), "w")
        context.width, context.height, context.pix_fmt = width, height, pixel_format
        context.time_base = Fraction(1, TARGET_FPS)
        context.framerate = TARGET_FPS
        context.thread_count = 4
        context.gop_size = 4 * TARGET_FPS
        # Keep colored glyph edges at full resolution. Limit sustained bitrate
        # without filling the link when a window is mostly still.
        max_kbps = max(3000, round(18000 * width * height / (MAX_WIDTH * MAX_HEIGHT)))
        options = {
            "preset": "veryfast", "tune": "zerolatency", "crf": "16",
            "maxrate": f"{max_kbps}k", "bufsize": f"{max_kbps // 4}k",
            "x264-params": "repeat-headers=1:scenecut=0",
        }
        if self.encoder != SOFTWARE:
            context.max_b_frames = 0
            context.bit_rate = max_kbps * 700
            context.colorspace = 6  # SMPTE 170M, the BT.601 matrix used by swscale.
            options = {"maxrate": f"{max_kbps}k", "bufsize": f"{max_kbps // 4}k"}
            if self.encoder == VIDEOTOOLBOX:
                context.flags |= av.codec.context.Flags.low_delay
                options.update(allow_sw="0", realtime="1", prio_speed="1")
            else:
                options.update(preset="p4", tune="ull", rc="vbr", cq="17",
                               delay="0", zerolatency="1", **{"spatial-aq": "1"})
        context.options = options
        context.open()
        self.context = context
        self.sequence = 0
        self.generation = token_hex(8)

    def encode(self, source, base_tag):
        try:
            return self.encode_frame(source, base_tag)
        except (av.FFmpegError, VideoCodecError) as error:
            if self.encoder == SOFTWARE or self.negotiated:
                raise VideoCodecError("H.264 编码失败") from error
        self.encoder = SOFTWARE
        self.context = None
        return self.encode(source, base_tag)

    def encode_frame(self, source, base_tag):
        # ScreenCaptureKit reuses its latest composed frame. PrintWindow gives
        # a fresh PIL image every time, so compare the RGB bytes in that case.
        native = isinstance(source, av.VideoFrame)
        width, height = source.width, source.height
        pixel_format = source.format.name if native else "rgb24"
        if self.encoder in HARDWARE_420:
            # Keep the encoder alive when an IME overlay temporarily needs RGB composition.
            width, height, pixel_format = (width + 1) & ~1, (height + 1) & ~1, "nv12"
        elif self.encoder == NVENC:
            pixel_format = "yuv444p"
        elif pixel_format not in ("bgr0", "rgb24"):
            pixel_format = "bgr0"
        size = width, height, pixel_format
        pixels = source if native else source.tobytes()
        synced = self.tag == base_tag and self.context is not None and size == self.format
        if synced and (pixels is self.previous or (not native and pixels == self.previous)):
            return None, self.tag, False
        frame = source if native else av.VideoFrame.from_image(source)
        if (frame.width, frame.height, frame.format.name) != size:
            frame = frame.reformat(width=width, height=height, format=pixel_format)
        if not synced:
            self.start(*size)
            self.format = size
        frame.pts = self.sequence
        packets = self.context.encode(frame)
        if len(packets) != 1 or not 0 < packets[0].size <= MAX_FRAME_BYTES:
            raise VideoCodecError("视频编码器未返回完整画面")
        packet = packets[0]
        self.sequence += 1
        self.tag = f'"{self.generation}-{self.sequence}"'
        self.previous = pixels
        return bytes(packet), self.tag, packet.is_keyframe


class Decoder:
    def __init__(self, hardware_profiles=()):
        self.context = None
        self.encoder = SOFTWARE
        self.hardware_profiles = hardware_profiles
        self.device = None

    def decode(self, payload, keyframe, encoder=SOFTWARE):
        try:
            if keyframe:
                codec = "hevc" if encoder in HEVC else "h264"
                device = hardware_decoder(codec) if HARDWARE_420.get(encoder) in self.hardware_profiles else None
                if device:
                    from av.codec.hwaccel import HWAccel
                    accel = HWAccel(device, allow_software_fallback=False)
                    self.context = av.CodecContext.create(codec, "r", hwaccel=accel)
                else:
                    self.context = av.CodecContext.create(codec, "r")
                self.device = device
                self.context.thread_count = 4
                self.context.thread_type = "SLICE"
                self.context.options = {"max_pixels": "3000000"}
                self.encoder = encoder
            if self.context is None or self.encoder != encoder:
                raise VideoCodecError("视频缺少关键帧")
            (frame,) = self.context.decode(av.Packet(payload))
            if self.device and not self.context.is_hwaccel:
                raise VideoCodecError("硬件解码不可用")
            if not (0 < frame.width <= MAX_WIDTH and 0 < frame.height <= MAX_HEIGHT):
                raise VideoCodecError("视频画面尺寸无效")
            return frame.reformat(format="rgb24")
        except (av.FFmpegError, ValueError) as error:
            self.context = None
            raise VideoCodecError("视频画面解码失败") from error
