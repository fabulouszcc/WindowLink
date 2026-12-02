"""Lossless transport compression for consecutive JPEG frames."""
import hashlib

import zstandard


DELTA_TYPE = "application/x-windowlink-zstd-delta"
MAX_FRAME_BYTES = 8_000_000


def frame_tag(frame):
    return '"' + hashlib.blake2s(frame, digest_size=12).hexdigest() + '"'


def raw_dictionary(frame):
    return zstandard.ZstdCompressionDict(frame, dict_type=zstandard.DICT_TYPE_RAWCONTENT)


def encode_delta(frame, previous):
    compressor = zstandard.ZstdCompressor(level=1, dict_data=raw_dictionary(previous))
    delta = compressor.compress(frame)
    return delta if len(delta) < len(frame) else None


def decode_delta(delta, previous, tag):
    if not previous:
        raise ValueError("画面差分缺少基准帧")
    try:
        size = zstandard.frame_content_size(delta)
        if not 0 < size <= MAX_FRAME_BYTES:
            raise ValueError("画面差分尺寸无效")
        decompressor = zstandard.ZstdDecompressor(dict_data=raw_dictionary(previous))
        frame = decompressor.decompress(delta, max_output_size=MAX_FRAME_BYTES, allow_extra_data=False)
    except zstandard.ZstdError as error:
        raise ValueError("画面差分解压失败") from error
    if frame_tag(frame) != tag:
        raise ValueError("画面差分校验失败")
    return frame
