"""File storage in the database, for serverless hosts with no lasting disk.

Files are served by care.views.stored_file, which checks the signed-in user may
see them; there is no public URL.
"""
import mimetypes

from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.urls import reverse
from django.utils.deconstruct import deconstructible


@deconstructible
class DatabaseStorage(Storage):
    def _model(self):
        from .models import StoredFile  # imported late: storage loads before the app registry

        return StoredFile

    def _open(self, name, mode="rb"):
        row = self._model().objects.get(name=name)
        f = ContentFile(bytes(row.content), name=name)
        f.content_type = row.content_type
        return f

    def _save(self, name, content):
        data = content.read()
        if isinstance(data, str):
            data = data.encode()
        content_type = getattr(content, "content_type", None) or mimetypes.guess_type(name)[0] or "application/octet-stream"
        self._model().objects.create(name=name, content=data, content_type=content_type, size=len(data))
        return name

    def exists(self, name):
        return self._model().objects.filter(name=name).exists()

    def delete(self, name):
        self._model().objects.filter(name=name).delete()

    def size(self, name):
        return self._model().objects.values_list("size", flat=True).get(name=name)

    def url(self, name):
        return reverse("stored_file", args=[name])
