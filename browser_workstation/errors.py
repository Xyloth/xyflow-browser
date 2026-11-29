"""Structured failures shared by the transport, broker, and browser adapter."""

class BrowserError(Exception):
    def __init__(self, code: str, message: str, ambiguous: bool = False):
        self.code = code
        self.message = message
        self.ambiguous = ambiguous
        super().__init__(message)

    def as_dict(self):
        return {"ok": False, "error": {"code": self.code, "message": self.message,
                                      "ambiguous": self.ambiguous}}
