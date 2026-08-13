class ExtractionError(Exception):
    """Base class for all custom exceptions in the extraction process."""
    def __init__(self, message, reason="unknown", repeat_op=True):
        self.message = message
        self.reason = reason
        self.repeat_op = repeat_op
        super().__init__(self.message)

class ToolNotFoundError(ExtractionError):
    """Raised when an external command-line tool (e.g., 7z, unrar) is not found."""
    def __init__(self, message, tool_name):
        super().__init__(message, reason="tool_missing", repeat_op=False)
        self.tool_name = tool_name

class ExecutionTimeoutError(ExtractionError):
    """Raised when a command execution times out."""
    def __init__(self, message, command):
        super().__init__(message, reason="timeout", repeat_op=True)
        self.command = command

class PasswordRequiredError(ExtractionError):
    """Raised when an archive is encrypted and requires a password."""
    def __init__(self, message="Archive is password-protected."):
        super().__init__(message, reason="password_required", repeat_op=True)

class PasswordFailedError(ExtractionError):
    """Raised when all provided passwords fail to decrypt the archive."""
    def __init__(self, message="No valid password was found for the archive."):
        super().__init__(message, reason="password_failed", repeat_op=True)

class CorruptArchiveError(ExtractionError):
    """Raised when the archive file is detected as corrupt or damaged."""
    def __init__(self, message):
        super().__init__(message, reason="corruption", repeat_op=False)

class UnsupportedFormatError(ExtractionError):
    """Raised for unsupported archive formats or compression methods."""
    def __init__(self, message):
        super().__init__(message, reason="unsupported_format", repeat_op=False)

class SystemError(ExtractionError):
    """Raised for system-level issues like disk full or permission errors."""
    def __init__(self, message):
        super().__init__(message, reason="system_error", repeat_op=True)

class FixableIssueError(ExtractionError):
    """Raised for potentially transient issues like an unexpected end of file."""
    def __init__(self, message):
        super().__init__(message, reason="fixable_issue", repeat_op=True)

class ListingFailedError(ExtractionError):
    """Raised when the contents of an archive cannot be listed."""
    def __init__(self, message):
        super().__init__(message, reason="list_failed", repeat_op=True)

class TestFailedError(ExtractionError):
    """Raised when the initial archive test fails for a non-password reason."""
    def __init__(self, message):
        super().__init__(message, reason="test_failed", repeat_op=True)

class SkippedEncryptedError(ExtractionError):
    """Raised when an encrypted archive is skipped because password testing is disabled."""
    def __init__(self, message="Encrypted archive skipped as password testing is disabled."):
        super().__init__(message, reason="encrypted_skipped", repeat_op=True)