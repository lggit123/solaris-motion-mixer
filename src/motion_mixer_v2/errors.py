"""Structured cook errors with the existing localized messages."""
from .strings import tr


class CookError(ValueError):
    def __init__(self, key, *, paths=(), row_index=None, message=None, **values):
        self.key = key
        self.paths = tuple(paths)
        self.row_index = row_index
        super().__init__(message if message is not None else tr(key, **values))

    def details(self):
        return {'key': self.key, 'paths': self.paths, 'row_index': self.row_index,
                'message': str(self)}
