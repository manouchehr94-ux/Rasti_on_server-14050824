"""Regression for owned vs borrowed image streams, including Windows handles."""
import io
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.test import SimpleTestCase
from PIL import Image

from apps.content.models import HeroSlide, validate_image_content


class ImageValidationHandleTests(SimpleTestCase):
    def _png(self):
        with io.BytesIO() as data:
            Image.new("RGB", (20, 20)).save(data, format="PNG")
            return data.getvalue()

    def test_committed_field_remains_closed_on_success_and_failure(self):
        with tempfile.TemporaryDirectory() as td:
            storage = FileSystemStorage(location=td)
            for name, blob in (("valid.png", self._png()), ("invalid.png", b"not an image")):
                with self.subTest(name=name):
                    storage.save(name, ContentFile(blob))
                    field = HeroSlide(desktop_image=name).desktop_image
                    field.storage = storage
                    self.assertTrue(field.closed)
                    handles = []
                    real_open = storage.open

                    def tracked_open(*args, **kwargs):
                        handle = real_open(*args, **kwargs)
                        handles.append(handle)
                        return handle

                    with patch.object(storage, "open", side_effect=tracked_open):
                        if name == "valid.png":
                            validate_image_content(field)
                        else:
                            with self.assertRaises(ValidationError):
                                validate_image_content(field)
                    self.assertTrue(handles)
                    self.assertTrue(all(handle.closed for handle in handles))
                    self.assertTrue(field.closed)
                    (Path(td) / name).unlink()  # Windows cannot unlink a live handle.

    def test_borrowed_upload_and_open_field_keep_position_and_ownership(self):
        with ContentFile(self._png(), name="upload.png") as upload:
            upload.seek(7)
            validate_image_content(upload)
            self.assertFalse(upload.closed)
            self.assertEqual(upload.tell(), 7)
        with tempfile.TemporaryDirectory() as td:
            storage = FileSystemStorage(location=td)
            name = storage.save("saved.png", ContentFile(self._png()))
            field = HeroSlide(desktop_image=name).desktop_image
            field.storage = storage
            with field.open("rb"):
                field.seek(5)
                validate_image_content(field)
                self.assertFalse(field.closed)
                self.assertEqual(field.tell(), 5)
            self.assertTrue(field.closed)
