"""Decode a still of the live entrance picture with PyAV."""

from io import BytesIO

CONF_JPEG_QUALITY = "snapshot_jpeg_quality"
JPEG_QUALITY = 90
MIN_JPEG_QUALITY, MAX_JPEG_QUALITY = 50, 95
CONF_PHOTO_DELAY = "station_photo_seconds"
CONF_STATION_QUALITY = "station_jpeg_quality"
CONF_QP = "stream_qp_max"
CONF_GOP = "stream_gop"
# Conservative subset of the device ranges. Absence keeps the station's values.
ENCODER_OPTIONS = {CONF_QP: (24, 48), CONF_GOP: (1, 30)}


def encoder_settings(options):
    for key, name, low, high in (
        (CONF_STATION_QUALITY, "photo-quality", 50, 95),
        (CONF_QP, "video-qp", *ENCODER_OPTIONS[CONF_QP]),
        (CONF_GOP, "video-gop", *ENCODER_OPTIONS[CONF_GOP]),
    ):
        value = options.get(key)
        if type(value) is int and low <= value <= high:
            yield f"{name}={value}"


def station_photo_seconds(options):
    """Zero leaves automatic JPEG capture at the device timing."""
    value = options.get(CONF_PHOTO_DELAY)
    return value if type(value) is int and 1 <= value <= 4 else 0


def jpeg_quality(options):
    """The saved quality of camera and visitor images, else the default."""
    value = options.get(CONF_JPEG_QUALITY)
    valid = type(value) is int and MIN_JPEG_QUALITY <= value <= MAX_JPEG_QUALITY
    return value if valid else JPEG_QUALITY


def live_jpeg(pictures, width=None, height=None, *, quality=JPEG_QUALITY):
    """Decode the most recent complete frame of this one H.264 picture group."""
    import av

    decoder = av.CodecContext.create("h264", "r")
    decoder.thread_count = 1
    last = None
    try:
        for picture in pictures:
            for frame in decoder.decode(av.Packet(picture)):
                last = frame
        for frame in decoder.decode(None):
            last = frame
    except av.FFmpegError:
        return None
    if last is None or last.is_corrupt:
        return None
    image = last.to_image()
    image.thumbnail((width or image.width, height or image.height))
    with BytesIO() as data:
        image.save(data, format="JPEG", quality=quality)
        return data.getvalue()


class LiveStill:
    """The newest picture of the running picture group, decoded only once.

    A request decodes just the pictures that arrived since the last request;
    a new group (it starts with a key picture) starts a new decoder, and an
    unchanged group returns the JPEG it made before. Requests are serialised
    by the caller and run in the executor.
    """

    def __init__(self):
        self._reset(None)

    def _reset(self, group):
        self.group = group
        self.decoder = None
        self.decoded = 0
        self.frame = None
        self.key = None
        self.jpeg = None

    def jpeg_of(self, group, pictures, width=None, height=None, quality=JPEG_QUALITY):
        """JPEG of the newest decodable picture of ``group`` (its ``pictures`` now)."""
        import av

        if group is not self.group or len(pictures) < self.decoded:
            self._reset(group)
        if self.decoder is None:
            self.decoder = av.CodecContext.create("h264", "r")
            self.decoder.thread_count = 1
        try:
            for picture in pictures[self.decoded :]:
                for frame in self.decoder.decode(av.Packet(picture)):
                    self.frame = frame
        except av.FFmpegError:
            self._reset(None)
            return None
        self.decoded = len(pictures)
        key = (self.decoded, width, height)
        if key == self.key:
            return self.jpeg
        if self.frame is None or self.frame.is_corrupt:
            # Nothing came out without draining the decoder: decode it whole.
            jpeg = live_jpeg(pictures, width, height, quality=quality)
        else:
            image = self.frame.to_image()
            image.thumbnail((width or image.width, height or image.height))
            with BytesIO() as data:
                image.save(data, format="JPEG", quality=quality)
                jpeg = data.getvalue()
        self.key, self.jpeg = key, jpeg
        return jpeg
