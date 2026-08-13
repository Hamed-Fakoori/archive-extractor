import os
import time
import structlog
from queue import Empty
from dataclasses import dataclass, asdict
from typing import List, Optional, Tuple
from datetime import datetime

from extractors import Zip7zExtractor, RarExtractor, ExtractionResult
from exceptions import ExtractionError
from log_manager import configure_logging
from utils import get_file_hash, get_pure_archive_format, find_archive_files
from events import Worker, Extraction

@dataclass
class JobInfo:
    """A structured representation of an archive extraction job."""
    entry_file: str
    all_parts: List[str]
    base_folder: str
    depth: int = 1
    parent_id: Optional[int] = None
    nested: bool = False

class ArchiveExtractorWorker:
    """
    A worker class that encapsulates the logic for processing a single archive extraction job.
    """
    def __init__(self, db_manager, passwords, force_mode, level_state, level_password, process_nested, queue, settings):
        self.db_manager = db_manager
        self.passwords = passwords
        self.force_mode = force_mode
        self.level_state = level_state
        self.level_password = level_password
        self.process_nested = process_nested
        self.queue = queue
        self.log = structlog.get_logger()
        self.settings = settings

    def extract_archive(self, job: JobInfo):
        """Orchestrates the extraction of a single archive job by calling helper methods."""
        structlog.contextvars.bind_contextvars(file_path=job.entry_file, depth=job.depth, parent_id=job.parent_id)
        self.log = structlog.get_logger()
        self.log.debug(Worker.JOB_START, message="Starting extraction job", job=job)
        
        should_record_in_db = job.depth <= self.level_state
        should_try_passwords = job.depth <= self.level_password
        record_id = None

        if should_record_in_db:
            record_id, should_continue = self._handle_pre_extraction_tasks(job)
            if not should_continue:
                self.log.debug(Worker.JOB_SKIP, message="Skipping job based on pre-extraction tasks")
                structlog.contextvars.clear_contextvars()
                return

        os.makedirs(job.base_folder, exist_ok=True)

        start_real_time = time.monotonic()
        start_proc_time = os.times()
        result = self._perform_extraction(job, should_try_passwords, record_id)
        end_real_time = time.monotonic()
        end_proc_time = os.times()

        if result.success and self.process_nested:
            self._process_nested_archives(job, record_id)

        self._cleanup_nested_archive(job, result)

        if should_record_in_db and record_id:
            timing = {
                'real_time': end_real_time - start_real_time,
                'user_time': (end_proc_time.user - start_proc_time.user) + (end_proc_time.children_user - start_proc_time.children_user),
                'sys_time': (end_proc_time.system - start_proc_time.system) + (end_proc_time.children_system - start_proc_time.children_system)
            }
            self._handle_post_extraction_tasks(job, result, timing, record_id)

        if job.parent_id:
            self.db_manager.increment_nested_processed_count(job.parent_id)
        
        self.log.debug(Worker.JOB_END, message="Finished extraction job")
        structlog.contextvars.clear_contextvars()


    def _handle_pre_extraction_tasks(self, job: JobInfo) -> Tuple[Optional[int], bool]:
        """Handles hashing, duplicate checking, and initial DB recording. Returns (record_id, should_continue)."""
        try:
            self.log.debug(Worker.PRE_HASH_START, message="Calculating file hash")
            file_hash = get_file_hash(job.entry_file)
            structlog.contextvars.bind_contextvars(file_hash=file_hash)
            self.log = self.log.bind(file_hash=file_hash)
            self.log.debug(Worker.PRE_HASH_END, message="File hash calculated")
        except Exception:
            self.log.exception(Extraction.HASH_ERROR, message=f"Error calculating hash for {job.entry_file}")
            file_hash = f"error_no_hash_{int(time.time())}"

        if not self.force_mode:
            self.log.debug(Worker.PRE_DUPLICATE_CHECK, message="Checking for duplicates")
            previous_run = self.db_manager.get_file_status(file_hash)
            if previous_run:
                record_to_clone_from = previous_run
                current_session_id = self.db_manager.get_current_session_id()
                is_processing_clone = record_to_clone_from['status'] in ['processing', 'cloned_processing']

                if record_to_clone_from['session_id'] == current_session_id:
                    self.log.info(Extraction.SKIPPED_DUPLICATE, message="Duplicate found in current session, cloning.", canonical_id=record_to_clone_from['canonical_id'])
                    self.db_manager.clone_and_record_duplicate(record_to_clone_from, new_file_path=job.entry_file, new_depth=job.depth, new_parent_id=job.parent_id, is_processing_clone=is_processing_clone)
                    self.db_manager.increment_counter('duplicate_count')
                    if job.parent_id: self.db_manager.increment_nested_processed_count(job.parent_id)
                    return None, False
                elif not record_to_clone_from['repeat_op']:
                    self.log.info(Extraction.SKIPPED_DUPLICATE, message="Non-repeatable duplicate from previous session, cloning.", canonical_id=record_to_clone_from['canonical_id'])
                    self.db_manager.clone_and_record_duplicate(record_to_clone_from, new_file_path=job.entry_file, new_depth=job.depth, new_parent_id=job.parent_id, is_processing_clone=False)
                    self.db_manager.increment_counter('duplicate_count')
                    if job.parent_id: self.db_manager.increment_nested_processed_count(job.parent_id)
                    return None, False
        try:
            self.log.debug(Worker.PRE_RECORD, message="Recording new extraction attempt")
            record_id = self.db_manager.record_extraction(job.entry_file, file_hash, 'processing', all_parts=job.all_parts, depth=job.depth, parent_id=job.parent_id, output_path=job.base_folder)
            return record_id, True
        except Exception:
            self.log.exception(Extraction.RECORD_ERROR, message=f"Failed to record processing start for {job.entry_file}")
            return None, False

    def _perform_extraction(self, job: JobInfo, should_try_passwords: bool, record_id: Optional[int]) -> ExtractionResult:
        """Selects an extractor and runs the extraction, returning the result."""
        try:
            mime_type = get_pure_archive_format(job.entry_file)
            self.log.debug(Worker.FORMAT_DETECT, message="Detected archive format", format=mime_type)
            extractor_class = {'zip': Zip7zExtractor, '7z': Zip7zExtractor, 'rar': RarExtractor}.get(mime_type)
            if extractor_class:
                extractor = extractor_class(file_path=job.entry_file, depth=job.depth, parent_id=job.parent_id, settings=self.settings)
                return extractor.extract(job.base_folder, self.passwords, try_passwords=should_try_passwords, db_manager=self.db_manager, record_id=record_id)
            else:
                self.log.warning(Worker.UNSUPPORTED, message="Unsupported archive format", format=mime_type)
                return ExtractionResult(False, None, 'unsupported_format', f"Unsupported format: {mime_type}", False)
        except ExtractionError as e:
            self.log.error(Extraction.FAILED, message=e.message, reason=e.reason)
            return ExtractionResult(False, None, e.reason, e.message, e.repeat_op)
        except Exception as e:
            self.log.exception(Extraction.GENERAL_EXCEPTION, message=f"General exception for {job.entry_file}")
            return ExtractionResult(False, None, 'worker_exception', str(e), True)

    def _handle_post_extraction_tasks(self, job: JobInfo, result: ExtractionResult, timing: dict, record_id: int):
        """Handles DB updates for a completed extraction."""
        status = 'success' if result.success else 'failure'
        self.log.debug(Worker.POST_UPDATE_DB, message="Updating database with extraction result", status=status, result=result, timing=timing)
        if result.success:
            self.log.info(Extraction.COMPLETE, message=f"Extracted successfully to {job.base_folder}")
        self.db_manager.update_extraction(
            record_id, status=status, real_time=timing['real_time'], user_time=timing['user_time'],
            sys_time=timing['sys_time'], output_path=job.base_folder, password_used=result.used_password,
            extra_detail=result.message, repeat_op=result.repeat_op, ended_at=datetime.now().isoformat()
        )
        final_record = self.db_manager.get_record_by_id(record_id)
        if final_record:
            self.db_manager.update_cloned_records(final_record['canonical_id'], final_record)

        counter = 'extracted_count' if result.success else 'error_count'
        self.db_manager.increment_counter(counter)

    def _process_nested_archives(self, parent_job: JobInfo, record_id: Optional[int]):
        """Finds and queues nested archives."""
        nested_scan_depth = parent_job.depth + 1
        self.log.debug(Worker.NESTED_SCAN, message="Scanning for nested archives", path=parent_job.base_folder)
        new_archive_jobs = find_archive_files(parent_job.base_folder, depth=parent_job.depth)
        if new_archive_jobs:
            self.log.info(Extraction.NESTED_FOUND, message=f"Found {len(new_archive_jobs)} new archive sets.")
            parent_id_to_update = record_id if record_id is not None else parent_job.parent_id
            if parent_id_to_update:
                self.db_manager.increment_nested_found_count(parent_id_to_update, len(new_archive_jobs))
            for new_job_info in new_archive_jobs:
                relative_path = os.path.relpath(new_job_info['entry_file'], parent_job.base_folder)
                nested_base_folder_name = relative_path + '.file'
                nested_job = JobInfo(
                    entry_file=new_job_info['entry_file'], all_parts=new_job_info['all_parts'],
                    base_folder=os.path.join(parent_job.base_folder, nested_base_folder_name),
                    nested=True, depth=nested_scan_depth, parent_id=(record_id or parent_job.parent_id)
                )
                self.log.debug(Worker.NESTED_QUEUE, message="Queueing nested archive job", job=nested_job)
                self.queue.put(asdict(nested_job))
                if nested_scan_depth <= self.level_state:
                    self.db_manager.increment_counter('total_files')

    def _cleanup_nested_archive(self, job: JobInfo, result: ExtractionResult):
        """Cleans up files related to a nested archive after extraction attempt."""
        if not job.nested: return
        try:
            if result.success:
                self.log.debug(Extraction.NESTED_CLEANUP, message="Attempting to delete successfully extracted nested archive.")
                for part_file in job.all_parts:
                    if os.path.exists(part_file):
                        self.log.debug(Worker.CLEANUP_DELETE_PART, message="Deleting nested archive part", part=part_file)
                        os.remove(part_file)
                self.log.info(Extraction.NESTED_DELETED, message="Successfully deleted nested archive parts.")
            elif os.path.exists(job.base_folder) and not os.listdir(job.base_folder):
                self.log.debug(Extraction.EMPTY_FOLDER_CLEANUP, message="Attempting to remove empty folder from failed nested extraction.")
                os.rmdir(job.base_folder)
                self.log.info(Extraction.EMPTY_FOLDER_REMOVED, message="Removed empty folder from failed nested extraction.")
        except Exception:
            self.log.exception(Extraction.POST_EXTRACTION_EXCEPTION, message="Unexpected error in post-extraction cleanup.")

def worker(queue, passwords, db_manager, force_mode, level_state, level_password, process_nested, log_dir, session_id, log_level, shutdown_event, settings):
    """The main function for a worker process. It configures logging and orchestrates the ArchiveExtractorWorker."""
    try:
        configure_logging(log_dir, str(session_id), log_level, level_state)
        log = structlog.get_logger().bind(session_id=session_id)
        log.info(Worker.START)

        extractor_worker = ArchiveExtractorWorker(db_manager, passwords, force_mode, level_state, level_password, process_nested, queue, settings)
        main_files_completed_logged = False

        while not shutdown_event.is_set():
            try:
                job_dict = queue.get(timeout=1)
                job = JobInfo(**job_dict)
                log.debug(Worker.QUEUE_GET, message="Got job from queue", job=job)
            except Empty:
                counters = db_manager.get_session_counters()
                processed = sum(counters.get(k, 0) for k in ['extracted_count', 'error_count', 'duplicate_count'])
                if queue.empty() and processed >= counters.get('total_files', 0):
                    log.debug(Worker.QUEUE_EMPTY, message="Queue is empty and all jobs processed, exiting")
                    break
                continue

            try:
                extractor_worker.extract_archive(job)
            except Exception:
                log.exception(Worker.UNHANDLED_ERROR, entry_file=job.entry_file)
            finally:
                if job.depth <= level_state:
                    counters = db_manager.get_session_counters()
                    processed = sum(counters.get(k, 0) for k in ['extracted_count', 'error_count', 'duplicate_count'])
                    total = counters.get('total_files', 0)
                    log.info(Extraction.PROGRESS, message=f"Processed: {processed}/{total} archive sets", processed_files=processed, total_files=total)
                    if process_nested and not main_files_completed_logged and total > 0 and processed >= total:
                        log.info(Extraction.NESTED_PROCESS, message="All main archives processed. Continuing with nested archives...")
                        main_files_completed_logged = True
                queue.task_done()
        log.info(Worker.END)
    except KeyboardInterrupt:
        structlog.get_logger().warning(Worker.INTERRUPT, message="Worker process interrupted, shutting down.")