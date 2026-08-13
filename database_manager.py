import sqlite3
import json
from datetime import datetime
import structlog
from events import DB

log = structlog.get_logger()

class DatabaseManager:
    """Manages database operations for extraction history and session tracking."""

    def __init__(self, db_path):
        self.db_path = db_path
        self.current_session_id = None
        self.init_database()

    def init_database(self):
        """Initialize the database tables and ensure schema is up-to-date."""
        log.debug(DB.INIT, message="Initializing database", db_path=self.db_path)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()

            cursor.execute('''
                CREATE TABLE IF NOT EXISTS extraction_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_path TEXT NOT NULL,
                    file_hash TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('success', 'failure', 'processing', 'cancelled', 'cloned_processing')),
                    output_path TEXT,
                    password_used TEXT,
                    extra_detail TEXT,
                    started_at TEXT,
                    ended_at TEXT,
                    session_id INTEGER,
                    processed_parts TEXT,
                    depth INTEGER,
                    parent_id INTEGER,
                    nested_archives_found INTEGER DEFAULT 0,
                    nested_archives_processed INTEGER DEFAULT 0,
                    repeat_op BOOLEAN DEFAULT 0 NOT NULL,
                    is_duplicate BOOLEAN DEFAULT 0 NOT NULL,
                    canonical_id INTEGER,
                    real_time REAL,
                    user_time REAL,
                    sys_time REAL,
                    FOREIGN KEY (canonical_id) REFERENCES extraction_history(id)
                )
            ''')
            
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS run_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    input_folder TEXT NOT NULL,
                    output_folder TEXT,
                    start_time TEXT NOT NULL,
                    end_time TEXT,
                    total_files INTEGER DEFAULT 0,
                    extracted_count INTEGER DEFAULT 0,
                    error_count INTEGER DEFAULT 0,
                    duplicate_count INTEGER DEFAULT 0,
                    process_count INTEGER,
                    force_mode BOOLEAN,
                    level_state INTEGER,
                    level_password INTEGER,
                    process_nested BOOLEAN,
                    real_time REAL,
                    user_time REAL,
                    sys_time REAL
                )
            ''')
            conn.commit()
        log.debug(DB.INIT_SUCCESS, message="Database initialized successfully")

    def get_file_status(self, file_hash):
        """Gets the entire last record for a given file hash to check its status."""
        log.debug(DB.GET_FILE_STATUS, message="Getting file status", file_hash=file_hash)
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute('''
                SELECT *
                FROM extraction_history
                WHERE file_hash = ?
                ORDER BY started_at DESC
                LIMIT 1
            ''', (file_hash,))
            return cursor.fetchone()

    def get_record_by_id(self, record_id):
        """Fetches a full record by its primary ID."""
        log.debug(DB.GET_RECORD_BY_ID, message="Getting record by ID", record_id=record_id)
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute('SELECT * FROM extraction_history WHERE id = ?', (record_id,))
            return cursor.fetchone()

    def clone_and_record_duplicate(self, record_to_clone, new_file_path, new_depth, new_parent_id, is_processing_clone=False):
        """Clones a canonical extraction record, but uses the metadata of the new duplicate file."""
        log.debug(DB.CLONE_DUPLICATE, message="Cloning duplicate record", new_file_path=new_file_path, canonical_id=record_to_clone['canonical_id'])
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            status = 'cloned_processing' if is_processing_clone else record_to_clone['status']
            extra_detail = f"Duplicate of record {record_to_clone['canonical_id']}"

            cursor.execute('''
                INSERT INTO extraction_history
                (file_path, file_hash, status, real_time, user_time, sys_time, output_path,
                 password_used, extra_detail, started_at, ended_at, session_id, processed_parts,
                 depth, parent_id, repeat_op, is_duplicate, canonical_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            ''', (
                new_file_path, record_to_clone['file_hash'], status,
                0, 0, 0, # Clones have no extraction time initially
                record_to_clone['output_path'], record_to_clone['password_used'],
                extra_detail, datetime.now().isoformat(),
                record_to_clone['ended_at'],
                self.current_session_id, record_to_clone['processed_parts'],
                new_depth, new_parent_id, record_to_clone['repeat_op'], record_to_clone['canonical_id']
            ))
            conn.commit()

    def update_cloned_records(self, canonical_id, final_record):
        """Finds and updates all records that were cloned from a processing task with the final result."""
        log.debug(DB.UPDATE_CLONED, message="Updating cloned records", canonical_id=canonical_id)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE extraction_history
                SET status = ?, real_time = ?, user_time = ?, sys_time = ?, output_path = ?, password_used = ?, 
                    extra_detail = ?, repeat_op = ?, ended_at = ?
                WHERE status = 'cloned_processing' AND canonical_id = ?
            ''', (
                final_record['status'], 0, 0, 0, # Cloned records don't get the time, only the status
                final_record['output_path'],
                final_record['password_used'], f"Duplicate of record {final_record['id']}",
                final_record['repeat_op'], final_record['ended_at'], canonical_id
            ))
            conn.commit()
            
    def record_password_found(self, record_id, password):
        """Quickly update only the password for a record as soon as it's found."""
        if not record_id:
            return
        log.debug(DB.RECORD_PASSWORD, message="Recording password found", record_id=record_id)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE extraction_history
                SET password_used = ?
                WHERE id = ?
            ''', (password, record_id))
            conn.commit()

    def record_extraction(self, file_path, file_hash, status, all_parts=None, depth=None, parent_id=None, output_path=None):
        """Record a new extraction attempt, initializing times to 0."""
        log.debug(DB.RECORD_EXTRACTION, message="Recording new extraction", file_path=file_path, status=status)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            parts_json = json.dumps(all_parts) if all_parts else None
            cursor.execute('''
                INSERT INTO extraction_history
                (file_path, file_hash, status, real_time, user_time, sys_time,
                 started_at, session_id, processed_parts, depth, parent_id, is_duplicate, output_path)
                VALUES (?, ?, ?, 0, 0, 0, ?, ?, ?, ?, ?, 0, ?)
            ''', (file_path, file_hash, status, datetime.now().isoformat(),
                  self.current_session_id, parts_json, depth, parent_id, output_path))
            
            record_id = cursor.lastrowid
            cursor.execute('UPDATE extraction_history SET canonical_id = ? WHERE id = ?', (record_id, record_id))
            conn.commit()
            log.debug(DB.RECORD_EXTRACTION_SUCCESS, message="Recorded new extraction", record_id=record_id)
            return record_id

    def update_extraction(self, record_id, status, real_time, user_time, sys_time, output_path=None, password_used=None, extra_detail=None, repeat_op=None, ended_at=None):
        """Update an existing extraction record with final status and timing."""
        log.debug(DB.UPDATE_EXTRACTION, message="Updating extraction record", record_id=record_id, status=status)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE extraction_history
                SET status = ?, real_time = ?, user_time = ?, sys_time = ?, output_path = ?,
                    password_used = ?, extra_detail = ?, repeat_op = ?, ended_at = ?
                WHERE id = ?
            ''', (status, real_time, user_time, sys_time, output_path,
                  password_used, extra_detail, repeat_op, ended_at, record_id))
            conn.commit()

    def increment_nested_found_count(self, record_id, count):
        """Atomically increments the number of nested archives found for a record."""
        log.debug(DB.INCREMENT_NESTED_FOUND, message="Incrementing nested found count", record_id=record_id, count=count)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE extraction_history
                SET nested_archives_found = nested_archives_found + ?
                WHERE id = ?
            ''', (count, record_id))
            conn.commit()

    def increment_nested_processed_count(self, parent_id):
        """Increment the processed count for the parent."""
        if not parent_id:
            return
        log.debug(DB.INCREMENT_NESTED_PROCESSED, message="Incrementing nested processed count", parent_id=parent_id)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE extraction_history
                SET nested_archives_processed = nested_archives_processed + 1
                WHERE id = ?
            ''', (parent_id,))
            conn.commit()

    def start_session(self, input_folder, output_folder, process_count, force_mode, level_state, level_password, process_nested):
        """Start a new extraction session."""
        log.debug(DB.START_SESSION, message="Starting new session")
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO run_sessions
                (input_folder, output_folder, start_time, process_count, force_mode, level_state, level_password, process_nested)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (input_folder, output_folder, datetime.now().isoformat(),
                  process_count, force_mode, level_state, level_password, process_nested))
            conn.commit()
            self.current_session_id = cursor.lastrowid
            log.debug(DB.START_SESSION_SUCCESS, message="Session started", session_id=self.current_session_id)
            return self.current_session_id

    def end_session(self, real_time, user_time, sys_time):
        """End the current extraction session and record final timing."""
        if not self.current_session_id:
            return
        log.debug(DB.END_SESSION, message="Ending session", session_id=self.current_session_id)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE run_sessions
                SET end_time = ?, real_time = ?, user_time = ?, sys_time = ?
                WHERE id = ?
            ''', (datetime.now().isoformat(), real_time, user_time, sys_time, self.current_session_id))
            conn.commit()

    def get_session_counters(self):
        """Get the current session counters."""
        if not self.current_session_id:
            return {}
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute('''
                SELECT total_files, extracted_count, error_count, duplicate_count
                FROM run_sessions
                WHERE id = ?
            ''', (self.current_session_id,))
            result = cursor.fetchone()
            return dict(result) if result else {}

    def increment_counter(self, counter_name, increment=1):
        """Increment a session counter."""
        if not self.current_session_id or counter_name not in ['total_files', 'extracted_count', 'error_count', 'duplicate_count']:
            return
        log.debug(DB.INCREMENT_COUNTER, message="Incrementing counter", counter=counter_name, increment=increment)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(f'UPDATE run_sessions SET {counter_name} = COALESCE({counter_name}, 0) + ? WHERE id = ?', (increment, self.current_session_id))
            conn.commit()

    def set_counter(self, counter_name, value):
        """Set a session counter to a specific value."""
        if not self.current_session_id or counter_name not in ['total_files', 'extracted_count', 'error_count', 'duplicate_count']:
            return
        log.debug(DB.SET_COUNTER, message="Setting counter", counter=counter_name, value=value)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(f'UPDATE run_sessions SET {counter_name} = ? WHERE id = ?', (value, self.current_session_id))
            conn.commit()

    def cancel_active_tasks(self):
        """Mark all currently 'processing' tasks as 'cancelled', set them as repeatable, and update any of their clones."""
        if not self.current_session_id: return 0
        
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            
            cursor.execute("SELECT id FROM extraction_history WHERE session_id = ? AND status = 'processing'", (self.current_session_id,))
            record_ids_to_cancel = [row[0] for row in cursor.fetchall()]

            if not record_ids_to_cancel:
                return 0
            
            log.debug(DB.CANCEL_TASKS, message="Cancelling active tasks", count=len(record_ids_to_cancel))

            update_details = ("Process was forcefully terminated by user (double Ctrl-C).", 1, self.current_session_id)
            placeholders = ','.join('?' for _ in record_ids_to_cancel)
            
            cursor.execute(f"UPDATE extraction_history SET status = 'cancelled', extra_detail = ?, repeat_op = ? WHERE session_id = ? AND id IN ({placeholders}) AND status = 'processing'",
                           update_details + tuple(record_ids_to_cancel))
            
            cancelled_count = cursor.rowcount

            cursor.execute(f"UPDATE extraction_history SET status = 'cancelled', extra_detail = ? WHERE canonical_id IN ({placeholders}) AND status = 'cloned_processing'",
                           (f"Original task cancelled by user.",) + tuple(record_ids_to_cancel))

            conn.commit()
            return cancelled_count

    def get_current_session_id(self):
        """Get the current session ID."""
        return self.current_session_id

    def close(self):
        """Close the database manager."""
        pass