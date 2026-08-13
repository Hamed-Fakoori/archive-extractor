import os
import re
import hashlib
import argparse
import logging
import structlog
from collections import defaultdict
from events import File, Passwords

# Get a logger instance for this module
log = structlog.get_logger()

# Suppress patoolib logging if it were used directly
logging.getLogger("patool").setLevel(logging.WARNING)

def _get_archive_set_identifier(filename, input_folder):
    """
    Generates a precise and consistent unique identifier for a multi-part archive set.
    """
    log.debug(File.IDENTIFIER_START, message="Getting archive set identifier", filename=filename)
    # Patterns for numbered parts. Order is important (more specific first).
    patterns = [
        # Format: archive.part001.rar
        {'pattern': re.compile(r'^(.*\.part)(\d+)(\.rar)$', re.IGNORECASE), 'type': 'dynamic'},
        # Format: archive (1).rar or (12).rar
        {'pattern': re.compile(r'^(.*?\s*\()(\d+)(\)\.rar)$', re.IGNORECASE), 'type': 'static'},
        # Format: archive.zip.001, archive.7z.001
        {'pattern': re.compile(r'^(.*\.(?:zip|7z))\.(\d{3,})$', re.IGNORECASE), 'type': 'dynamic'},
        # Format: archive.r00
        {'pattern': re.compile(r'^(.*\.r)(\d{2,})$', re.IGNORECASE), 'type': 'dynamic'},
        # Format: archive.z01
        {'pattern': re.compile(r'^(.*\.z)(\d{2,})$', re.IGNORECASE), 'type': 'dynamic'},
    ]

    # First, check against specific, numbered patterns.
    for p in patterns:
        match = p['pattern'].match(filename)
        if match:
            groups = match.groups()
            prefix = groups[0]
            digits = groups[1]
            suffix = groups[2] if len(groups) > 2 else ''

            if p['type'] == 'dynamic':
                placeholder = '#' * len(digits)
            else:
                placeholder = '#'
            identifier = f"{prefix}{placeholder}{suffix}"
            log.debug(File.IDENTIFIER_MATCH, message="Matched pattern", pattern=p['pattern'].pattern, identifier=identifier)
            return identifier

    # Handle generic numeric splits (.001, .002)
    generic_numeric_match = re.match(r'^(.*)\.(\d{3,})$', filename)
    if generic_numeric_match:
        prefix = generic_numeric_match.group(1)
        if not prefix.lower().endswith(('.zip', '.7z')):
            placeholder = '#' * len(generic_numeric_match.group(2))
            identifier = f"{prefix}.{placeholder}"
            log.debug(File.IDENTIFIER_MATCH, message="Matched generic numeric pattern", identifier=identifier)
            return identifier

    # Special Handling for main files (.rar/.zip) that are part of a set
    try:
        files_in_dir = os.listdir(input_folder)
        
        if filename.lower().endswith('.rar'):
            base = os.path.splitext(os.path.basename(filename))[0]
            r_pattern = re.compile(rf'^{re.escape(base)}\.r(\d{{2,}})$', re.IGNORECASE)
            for f in files_in_dir:
                match = r_pattern.match(f)
                if match:
                    placeholder = '#' * len(match.group(1))
                    identifier = f"{base}.r{placeholder}"
                    log.debug(File.IDENTIFIER_MATCH, message="Matched main .rar file with parts", identifier=identifier)
                    return identifier

        if filename.lower().endswith('.zip'):
            base = os.path.splitext(os.path.basename(filename))[0]
            z_pattern = re.compile(rf'^{re.escape(base)}\.z(\d{{2,}})$', re.IGNORECASE)
            for f in files_in_dir:
                match = z_pattern.match(f)
                if match:
                    placeholder = '#' * len(match.group(1))
                    identifier = f"{base}.z{placeholder}"
                    log.debug(File.IDENTIFIER_MATCH, message="Matched main .zip file with parts", identifier=identifier)
                    return identifier
    except (OSError, IndexError):
        pass
    
    log.debug(File.IDENTIFIER_NO_MATCH, message="No specific pattern matched, using filename as identifier", filename=filename)
    return filename


def find_archive_files(input_folder,depth=1):
    """
    Finds all archive files, groups them into distinct sets, and returns a list of jobs.
    """
    KNOWN_ARCHIVE_EXTENSIONS = {'.rar', '.zip', '.7z'}
    archive_groups = defaultdict(list)
    log.info(File.SCANNING, message=f"Scanning directory for archives: {input_folder}", folder=input_folder, depth=depth)

    def _is_plausible_archive_candidate(filename):
        if any(filename.lower().endswith(ext) for ext in KNOWN_ARCHIVE_EXTENSIONS):
            return True
        if re.search(r'\.(?:r\d{2,}|z\d{2,}|\d{3,})$', filename, re.IGNORECASE):
            return True
        if re.search(r'\.part\d+|\(\d+\)\.rar', filename, re.IGNORECASE):
            return True
        return False

    for root, _, files in os.walk(input_folder):
        for f in files:
            if not _is_plausible_archive_candidate(f):
                continue
            
            set_identifier_basename = _get_archive_set_identifier(f, root)
            full_path = os.path.join(root, f)
            group_key = (root, set_identifier_basename)
            log.debug(File.GROUPING, message="Grouping file", file=full_path, group_key=group_key)
            archive_groups[group_key].append(full_path)

    jobs_to_process = []

    def get_part_number(file_path):
        """
        Determines the sorting order of a file within a multi-part set.
        """
        filename = os.path.basename(file_path)
        
        if filename.lower().endswith('.rar'):
            base = os.path.splitext(filename)[0]
            dir_path = os.path.dirname(file_path)
            try:
                if any(re.match(rf'^{re.escape(base)}\.r\d{{2,}}$', f, re.IGNORECASE) for f in os.listdir(dir_path)):
                    return -1
            except OSError: pass

        if filename.lower().endswith('.zip'):
            base = os.path.splitext(filename)[0]
            dir_path = os.path.dirname(file_path)
            try:
                if any(re.match(rf'^{re.escape(base)}\.z\d{{2,}}$', f, re.IGNORECASE) for f in os.listdir(dir_path)):
                    return 9999
            except OSError: pass

        match = re.search(
            r'\.part(\d+)\.rar$|'
            r'\((\d+)\)\.rar$|'
            r'\.(?:zip|7z)\.(\d{3,})$|'
            r'\.r(\d{2,})$|'
            r'\.z(\d{2,})$|'
            r'\.(\d{3,})$',
            filename,
            re.IGNORECASE
        )
        if match:
            num_str = next((g for g in match.groups() if g is not None), None)
            if num_str:
                return int(num_str)
                
        return float('inf')

    for (set_dir, set_base), file_paths in archive_groups.items():
        if not file_paths:
            continue

        file_paths.sort(key=get_part_number)
        entry_file = file_paths[0]
        
        job_info = {
            "set_identifier": set_base,
            "entry_file": entry_file,
            "all_parts": file_paths
        }
        log.debug(File.JOB_CREATED, message="Created job for archive set", job=job_info)
        jobs_to_process.append(job_info)

    return sorted(jobs_to_process, key=lambda j: j['entry_file'])


def get_pure_archive_format(archive_path):
    """
    Get the archive format of a file.
    """
    ext = os.path.splitext(archive_path)[1].lower()
    lower_path = archive_path.lower()
    
    if '.rar' in lower_path or ext in ['.r00', '.r01'] or '.part' in lower_path:
        return 'rar'
    if '.7z' in lower_path or re.search(r'\.\d{3,}$', ext):
        return '7z'
    if '.zip' in lower_path or ext in ['.z01']:
        return 'zip'
        
    if 'rar' in _get_archive_set_identifier(os.path.basename(archive_path), os.path.dirname(archive_path)):
        return 'rar'
        
    return None

def get_file_hash(file_path, read_size=10 * 1024 * 1024 * 1024):
    """Calculate SHA256 hash of a file."""
    try:
        hasher = hashlib.sha256()
        with open(file_path, 'rb') as f:
            chunk_size = 8 * 1024 * 1024
            total_read = 0
            while total_read < read_size:
                chunk = f.read(min(chunk_size, read_size - total_read))
                if not chunk:
                    break
                hasher.update(chunk)
                total_read += len(chunk)
        return hasher.hexdigest()
    except Exception as e:
        raise IOError(f"Error calculating hash for {file_path}: {str(e)}")

def load_passwords(passwords_path):
    """Load passwords from file."""
    passwords = []
    if passwords_path and os.path.exists(passwords_path):
        try:
            with open(passwords_path, 'r', encoding='utf-8') as f:
                _passwords = f.readlines()
                passwords = [password.strip() for password in _passwords if password.strip()]
            log.info(Passwords.LOADED, message=f"Loaded {len(passwords)} passwords",
                           password_file=passwords_path, password_count=len(passwords))
        except Exception:
            log.exception(Passwords.FILE_ERROR, message="Failed to read password file",
                                password_file=passwords_path)
    else:
        log.info(Passwords.NONE, message="No password file provided or file not found",
                        password_file=passwords_path)
    return passwords

def validate_readable_file(path):
    """Validate that a file is readable."""
    try:
        if not os.path.exists(path):
            raise FileNotFoundError(f"File does not exist: {path}")
        if not os.path.isfile(path):
            raise IsADirectoryError(f"Not a file: {path}")
        if not os.access(path, os.R_OK):
            raise PermissionError(f"Cannot read file: {path}")
        return path
    except Exception as e:
        raise argparse.ArgumentTypeError(f"Error with file: {e}")

def validate_input_directory(path):
    """Validate that an input directory is readable and non-empty."""
    try:
        if not os.path.exists(path):
            raise FileNotFoundError(f"Directory does not exist: {path}")
        if not os.path.isdir(path):
            raise NotADirectoryError(f"Not a directory: {path}")
        if not os.access(path, os.R_OK):
            raise PermissionError(f"Cannot read from directory: {path}")
        if not os.listdir(path):
            raise ValueError(f"Directory is empty: {path}")
        return path
    except Exception as e:
        raise argparse.ArgumentTypeError(f"Error with directory: {e}")

def validate_directory(path):
    """Validate that a directory is writable, creating it if necessary."""
    try:
        if not os.path.exists(path):
            os.makedirs(path, exist_ok=True)
        if not os.access(path, os.W_OK):
            raise PermissionError(f"Cannot write to directory: {path}")
        return path
    except Exception as e:
        raise argparse.ArgumentTypeError(f"Error with directory: {e}")