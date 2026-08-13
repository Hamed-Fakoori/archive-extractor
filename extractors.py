import os
import re
import subprocess
import structlog
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List, Optional

from events import Extractor, Extraction
from exceptions import (
    ExtractionError, ToolNotFoundError, ExecutionTimeoutError, PasswordRequiredError,
    CorruptArchiveError, UnsupportedFormatError, SystemError, FixableIssueError,
    ListingFailedError, TestFailedError, SkippedEncryptedError, PasswordFailedError
)

@dataclass
class SubprocessResult:
    """Represents the raw result of a subprocess execution."""
    returncode: int
    stdout: str
    stderr: str

@dataclass
class ExtractionResult:
    """Represents the final result of an extraction attempt."""
    success: bool
    used_password: Optional[str]
    reason: str
    message: str
    repeat_op: bool

@dataclass
class ListResult:
    """Represents the result of listing archive contents."""
    filename: Optional[str]
    error_message: Optional[str] = None

@dataclass
class TestResult:
    """Represents the result of a password test."""
    status: str
    error_message: Optional[str] = None

@dataclass
class ErrorPattern:
    """A structured way to define an error signature."""
    pattern: str
    exception: type[ExtractionError]
    reason: str

@dataclass
class WarningPattern:
    """A structured way to define a non-fatal warning signature."""
    pattern: str
    reason: str


class BaseExtractor(ABC):
    """Abstract base class for archive extractors using the Template Method pattern."""

    def __init__(self, file_path: str, depth: int, parent_id: Optional[int], settings: dict) -> None:
        self.file_path: str = file_path
        self.file_name: str = os.path.basename(file_path)
        self.error_patterns: List[ErrorPattern] = []
        self.warning_patterns: List[WarningPattern] = []
        self.log = structlog.get_logger().bind(file_name=self.file_name)
        self.settings = settings


    @abstractmethod
    def _build_list_command(self) -> List[str]:
        pass

    @abstractmethod
    def _parse_list_output(self, stdout: str, stderr: str) -> ListResult:
        pass

    @abstractmethod
    def _build_test_command(self, target_filename: str, password: str = "") -> List[str]:
        pass

    @abstractmethod
    def _build_extract_command(self, output_path: str, password: str = "") -> List[str]:
        pass

    def _execute_command(self, command: List[str], timeout: Optional[int] = None) -> SubprocessResult:
        """Execute a shell command and return its result."""
        try:
            with subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace"
            ) as process:
                stdout, stderr = process.communicate(timeout=timeout)
                self.log.debug(Extractor.COMMAND_STDOUT, message="Command stdout", stdout=stdout.strip())
                if stderr:
                    self.log.debug(Extractor.COMMAND_STDERR, message="Command stderr", stderr=stderr.strip())
                return SubprocessResult(process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            process.kill()
            self.log.warning(Extractor.EXECUTION_TIMEOUT, message=f"Command timed out after {timeout}s", command=" ".join(command))
            raise ExecutionTimeoutError(f"Command timed out: {' '.join(command)}", command=" ".join(command))
        except FileNotFoundError:
            self.log.error(Extractor.TOOL_MISSING, message=f"Tool '{command[0]}' not found in PATH.", command=" ".join(command))
            raise ToolNotFoundError(f"Tool '{command[0]}' not found in PATH.", tool_name=command[0])
        except Exception as e:
            self.log.error(Extractor.EXECUTION_ERROR, message="Unexpected error in command", command=" ".join(command), error=str(e))
            raise ExtractionError(f"Unexpected execution error: {e}", reason="execution_error")

    def _classify_result(self, result: SubprocessResult) -> List[str]:
        """
        Classify the result, raising an exception for fatal errors
        and returning a list of non-fatal warning messages.
        """
        if result.returncode == 0:
            return []

        stderr = result.stderr.lower().strip() if result.stderr else ""
        
        # Check for fatal errors first.
        for error in self.error_patterns:
            if re.search(error.pattern, stderr):
                self.log.debug(Extractor.CLASSIFY_FATAL, message="Matched fatal error pattern", pattern=error.pattern)
                raise error.exception(result.stderr.strip())

        # If no fatal errors were found, check for non-fatal warnings.
        warnings_found = []
        for warn_pattern in self.warning_patterns:
            if re.search(warn_pattern.pattern, stderr):
                self.log.debug(Extractor.CLASSIFY_WARNING, message="Matched warning pattern", pattern=warn_pattern.pattern)
                warnings_found.append(f"{warn_pattern.reason.upper()} {result.stderr.strip()}")
        
        if warnings_found:
            return list(set(warnings_found))

        # Handle generic non-fatal return codes (like '1' from 7z) if no other pattern matched.
        if result.returncode == 1:
            self.log.warning(Extraction.WARNING_FOUND, reason="non_fatal_code", message=result.stderr.strip())
            return [f"NON_FATAL_CODE {result.stderr.strip()}"]

        # If we reach here, it's an unhandled error.
        raise ExtractionError(f"Unknown error (code {result.returncode}): {result.stderr.strip()}", reason="unknown_error")

    def _list_first_file(self) -> str:
            """List the first valid file in the archive, raising an exception on failure."""
            cmd = self._build_list_command()
            try:
                extractor_proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace"
                )
                filter_proc = subprocess.Popen(
                    ["awk", 'NF < 4 || ($3 !~ /^D/ && $4 != 0)'],
                    stdin=extractor_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    errors="replace"
                )
                if extractor_proc.stdout:
                    extractor_proc.stdout.close()

                head_proc = subprocess.Popen(
                    ["head", "-n", str(self.settings.get("list_head_lines", 100))],
                    stdin=filter_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    errors="replace"
                )
                if filter_proc.stdout:
                    filter_proc.stdout.close()

                stdout, _ = head_proc.communicate(timeout=self.settings.get("timeouts", {}).get("list_head", 320))
                _, stderr = extractor_proc.communicate(timeout=self.settings.get("timeouts", {}).get("list_proc", 300))

                self.log.debug(Extractor.COMMAND_STDOUT, message="List command stdout", stdout=stdout.strip())
                if stderr:
                    self.log.debug(Extractor.COMMAND_STDERR, message="List command stderr", stderr=stderr.strip())

                if extractor_proc.returncode in [0, 1, -13]:
                    list_result = self._parse_list_output(stdout, stderr)
                    if list_result.filename:
                        self.log.debug(Extractor.LIST_SUCCESS, message="Found first file to test", filename=list_result.filename)
                        return list_result.filename
                    raise ListingFailedError(list_result.error_message or "Listing failed: No non-empty files found to test.")

                self._classify_result(SubprocessResult(extractor_proc.returncode, stdout, stderr))

            except subprocess.TimeoutExpired:
                self.log.warning(Extractor.LIST_TIMEOUT, message=f"Listing timed out for {self.file_path}")
                raise ListingFailedError("Listing command timed out.")
            except FileNotFoundError as e:
                self.log.error(Extractor.LIST_ENV_ERROR, message=f"Requires Linux-like environment with '{e.filename}'")
                raise ExtractionError(f"Command '{e.filename}' not found. Requires Linux-like environment.", reason="env_error", repeat_op=False)
            except ExtractionError as e:
                raise ListingFailedError(f"Listing failed: {e.message}") from e
            except Exception as e:
                self.log.error(Extractor.LIST_ERROR, message=f"Error listing {self.file_path}", error=str(e))
                raise ListingFailedError(f"An unexpected error occurred during listing: {e}")

            raise ListingFailedError("An unknown error occurred during the listing process.")

    def _test_password(self, filename: str, password: str = "") -> bool:
        """Test a password, returning True if correct, raising an exception otherwise."""
        cmd = self._build_test_command(filename, password)
        try:
            result = self._execute_command(cmd, timeout=None)
            self._classify_result(result)
            self.log.debug(Extractor.PASSWORD_TEST, message="Password test successful")
            return True
        except PasswordRequiredError:
            self.log.debug(Extractor.PASSWORD_TEST, message="Password test failed(Password Required)")
            return False
        except ExtractionError as e:
            self.log.debug(Extractor.PASSWORD_TEST, message=f"Password test failed({e.message})")
            raise TestFailedError(f"Initial archive test failed: {e.message}")

    def extract(self, output_path: str, passwords: Optional[List[str]] = None, try_passwords: bool = True, db_manager=None, record_id=None) -> ExtractionResult:
        """
        Extract the archive, returning an ExtractionResult on success, or raising an ExtractionError on failure.
        """
        passwords = passwords or []
        first_file = self._list_first_file()

        is_encrypted = (first_file == "password_protected_file")
        if not is_encrypted:
            try:
                is_encrypted = not self._test_password(first_file)
            except TestFailedError as e:
                 raise e

        if not is_encrypted:
            self.log.info(Extractor.NO_PASS, message=f"No password needed for {self.file_path}")
            cmd = self._build_extract_command(output_path)
            self.log.debug(Extractor.COMMAND_BUILD, message="Built extract command", command=" ".join(cmd))
            result = self._execute_command(cmd)
            warnings = self._classify_result(result)
            final_message = "Extraction successful"
            if warnings:
                final_message += " with warnings: " + " | ".join(warnings)
            return ExtractionResult(True, None, "success", final_message, False)

        if not try_passwords:
            raise SkippedEncryptedError()

        self.log.info(Extractor.SEARCH_PASS, message=f"Encrypted archive, searching for password: {self.file_path}")
        for i, password in enumerate(passwords, 1):
            self.log.debug(Extractor.PASSWORD_TEST, message=f"Testing password #{i}")
            try:
                if self._test_password(first_file, password):
                    self.log.info(Extractor.PASS_FOUND, message=f"Password found at index {i}")
                    if db_manager and record_id:
                        db_manager.record_password_found(record_id, password)
                    cmd = self._build_extract_command(output_path, password)
                    self.log.debug(Extractor.COMMAND_BUILD, message="Built extract command with password", command=" ".join(cmd).replace(password, '********'))
                    result = self._execute_command(cmd)
                    warnings = self._classify_result(result)
                    final_message = "Extraction successful with password"
                    if warnings:
                        final_message += " and warnings: " + " | ".join(warnings)
                    return ExtractionResult(True, password, "success", final_message, False)
            except TestFailedError:
                 raise
        
        raise PasswordFailedError()


class Zip7zExtractor(BaseExtractor):
    """Extractor for ZIP archives using 7z."""
    def __init__(self, file_path: str, depth: int, parent_id: Optional[int], settings: dict) -> None:
        super().__init__(file_path, depth, parent_id, settings)
        self.warning_patterns = [
            WarningPattern(r"file name too long|path too long", "filename_too_long"),
        ]
        self.error_patterns = [
            ErrorPattern(r"wrong password|incorrect password|password required|cannot (decrypt|open encrypted)|error: wrong password", PasswordRequiredError, "password_required"),
            ErrorPattern(r"crc (failed|error)|data error|is not archive|headers error|file is broken|unsupported compression method|archive is corrupt", CorruptArchiveError, "corruption"),
            ErrorPattern(r"unexpected end of (archive|file|data)", FixableIssueError, "fixable_issue"),
            ErrorPattern(r"no space left|disk full|permission denied|(input/output|io) error|cannot create directory", SystemError, "system_error"),
            ErrorPattern(r"unsupported|unknown (format|method)|cannot handle this format", UnsupportedFormatError, "unsupported_format"),
        ]

    def _build_list_command(self) -> List[str]:
        return ["7z", "l", "-ba", "--", self.file_path]

    def _parse_list_output(self, stdout: str, stderr: str) -> ListResult:
        if any(re.search(p.pattern, stderr.lower()) for p in self.error_patterns if p.reason == "password_required"):
            return ListResult("password_protected_file")

        for line in stdout.splitlines():
            match = re.search(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\s+([\.DARCHS]+)\s+\d+\s+\d+\s+(.*)$", line)
            if match and not match.group(1).startswith("D") and match.group(2).strip():
                return ListResult(match.group(2).strip())
        return ListResult(None, "Listing failed: The archive appears to be empty or corrupt.")

    def _build_test_command(self, target_filename: str, password: str = "") -> List[str]:
        return ["7z", "t", f"-p{password.strip() if password else ''}", "-y", self.file_path, "--", target_filename]

    def _build_extract_command(self, output_path: str, password: str = "") -> List[str]:
        return ["7z", "x", "-y", f"-p{password.strip() if password else ''}", f"-o{output_path}", "--", self.file_path]

class RarExtractor(BaseExtractor):
    """Extractor for RAR archives using unrar."""
    def __init__(self, file_path: str, depth: int, parent_id: Optional[int], settings: dict) -> None:
        super().__init__(file_path, depth, parent_id, settings)
        self.warning_patterns = [
            WarningPattern(r"file name too long|cannot create file", "filename_too_long"),
        ]
        self.error_patterns = [
            ErrorPattern(r"wrong password|incorrect password|password incorrect|specified password is incorrect|crc failed in encrypted file|cannot open encrypted file", PasswordRequiredError, "password_required"),
            ErrorPattern(r"corrupt|damaged|header is corrupt|unknown archive format", CorruptArchiveError, "corruption"),
            ErrorPattern(r"unexpected end of (archive|file|data)|checksum error|archive is incomplete", FixableIssueError, "fixable_issue"),
            ErrorPattern(r"no space left|disk full|permission denied|(input/output|io) error|write error", SystemError, "system_error"),
            ErrorPattern(r"unsupported|unknown format|not a rar archive|version not supported", UnsupportedFormatError, "unsupported_format"),
        ]

    def _build_list_command(self) -> List[str]:
        return ["unrar", "lb", "-idp", "-@", "--", self.file_path]

    def _parse_list_output(self, stdout: str, stderr: str) -> ListResult:
        if any(re.search(p.pattern, stderr.lower()) for p in self.error_patterns if p.reason == "password_required"):
            return ListResult("password_protected_file")

        for line in stdout.splitlines():
            filename = line.strip()
            if filename:
                cmd = ["unrar", "t", "-idp", "-@", "-p-", "-y", self.file_path, "--", filename]
                try:
                    result = self._execute_command(cmd, timeout=None)
                    if result.returncode != 6:
                        return ListResult(filename)
                except ExtractionError:
                    continue
        return ListResult(None, "Listing failed: Could not find a readable file to test. The archive may be empty or corrupt.")

    def _build_test_command(self, target_filename: str, password: str = "") -> List[str]:
        pass_arg = f"-p{password.strip()}" if password else "-p-"
        return ["unrar", "t", "-idp", "-@", pass_arg, "-y", self.file_path, "--", target_filename]

    def _build_extract_command(self, output_path: str, password: str = "") -> List[str]:
        pass_arg = f"-p{password.strip()}" if password else "-p-"
        return ["unrar", "x", "-y", "-idp", "-@", pass_arg, f"-op{output_path}", "--", self.file_path]