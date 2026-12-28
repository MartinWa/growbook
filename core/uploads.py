"""Stop oversized multipart uploads before they fill temporary storage."""

import re

from django.conf import settings
from django.core.files.uploadhandler import FileUploadHandler, StopUpload
from django.utils.translation import gettext as _

# Every additional capture action block names its new planting's photos "block<n>-planting-photos".
BLOCK_PLANTING_PHOTOS = re.compile(r"^block[1-9][0-9]*-planting-photos$")


class PhotoLimitUploadHandler(FileUploadHandler):
    def __init__(self, request=None):
        super().__init__(request)
        self.total = 0
        self.current = 0
        self.count = 0
        self.planting_count = 0
        self.block_counts = {}

    def reject(self, message):
        self.request.photo_upload_error = message
        raise StopUpload(connection_reset=False)

    def new_file(self, *args, **kwargs):
        super().new_file(*args, **kwargs)
        self.current = 0
        if self.request.path == "/capture/" and self.field_name == "planting-photos":
            self.planting_count += 1
            count = self.planting_count
        elif self.request.path == "/capture/" and BLOCK_PLANTING_PHOTOS.match(
            self.field_name or ""
        ):
            # Each additional block's new planting is its own photo owner, like block 0's.
            count = self.block_counts.get(self.field_name, 0) + 1
            self.block_counts[self.field_name] = count
        else:
            self.count += 1
            count = self.count
        if count > settings.PHOTO_MAX_COUNT:
            self.reject(_("Too many photos were selected. Nothing was saved."))

    def receive_data_chunk(self, raw_data, start):
        self.current += len(raw_data)
        self.total += len(raw_data)
        if self.current > settings.PHOTO_MAX_FILE_BYTES:
            self.reject(_("A photo exceeds the per-photo upload limit. Nothing was saved."))
        if self.total > settings.PHOTO_MAX_TOTAL_BYTES:
            self.reject(_("The photos exceed the total upload limit. Nothing was saved."))
        return raw_data

    def file_complete(self, file_size):
        return None
