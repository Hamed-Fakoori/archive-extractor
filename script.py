import os
import sys
import time
import logging
import argparse
import multiprocessing
import structlog
from dataclasses import asdict

from database_manager import DatabaseManager
from log_manager import configure_logging
from utils import load_passwords, find_archive_files, validate_directory, validate_input_directory, validate_readable_file
from worker import worker, JobInfo
from events import App, Process, Extraction

# Temporary settings for extraction
EXTRACTION_SETTINGS = {
    "timeouts": {
        "list_head": 320,
        "list_proc": 300
    },
    "list_head_lines": 100
}

def main(input_folder, process_count, passwords_path, extracts_dir, log_dir, log_level, force_mode, cli_command, level_state, level_password, process_nested, head_lines):
    """Main function to orchestrate the extraction process using multiprocessing."""
    global EXTRACTION_SETTINGS
    EXTRACTION_SETTINGS['list_head_lines'] = head_lines

    manager = multiprocessing.Manager()
    queue = manager.Queue()
    shutdown_event = manager.Event()
    
    start_real_time = time.monotonic()
    start_proc_time = os.times()

    db_path = os.path.join(os.path.dirname(__file__), "extraction_history.db")
    db_manager = DatabaseManager(db_path)

    if not log_dir:
        run_dir = os.path.dirname(os.path.abspath(__file__))
        log_dir = os.path.join(run_dir, 'logs')

    session_id = db_manager.start_session(input_folder, extracts_dir, process_count, force_mode, level_state, level_password, process_nested)
    configure_logging(log_dir, str(session_id), log_level, level_state)
    log = structlog.get_logger()
    structlog.contextvars.bind_contextvars(session_id=session_id)

    processes = []
    
    try:
        metadata = {
            "command": cli_command, "input": input_folder, "output": extracts_dir,
            "settings": {
                "processes": process_count, "passwords_file": passwords_path, "force": force_mode,
                "log_dir": log_dir, "log_level": logging.getLevelName(log_level), "level_state": level_state,
                "level_password": level_password, "process_nested": process_nested,
                "head_lines": head_lines
            },
            "session_id": session_id, "start_time": time.time()
        }
        log.info(App.START, message=f"Starting extraction in folder: {input_folder}", config=metadata)

        passwords = load_passwords(passwords_path)
        base_extraction_folder = extracts_dir if extracts_dir else os.path.join(input_folder, "extracted_files")
        os.makedirs(base_extraction_folder, exist_ok=True)

        archive_jobs = find_archive_files(input_folder)
        total_jobs = len(archive_jobs)

        if not total_jobs:
            log.info(App.NO_FILES, message="No archive sets found to process.")
            return

        db_manager.set_counter('total_files', total_jobs)
        log.info(Extraction.PROGRESS, message=f"Processed: 0/{total_jobs} archive sets",
                        total_files=total_jobs, processed_files=0)

        for job_dict in archive_jobs:
            relative_path = os.path.relpath(job_dict['entry_file'], input_folder)            
            base_folder_name = relative_path

            job = JobInfo(
                entry_file=job_dict['entry_file'],
                all_parts=job_dict['all_parts'],
                base_folder=os.path.join(base_extraction_folder, base_folder_name),
                depth=1,
                parent_id=None
            )
            log.debug(App.QUEUE_PUT, message="Adding job to queue", job=job)
            queue.put(asdict(job))

        for i in range(process_count):
            process = multiprocessing.Process(target=worker, args=(queue, passwords, db_manager, force_mode, level_state, level_password, process_nested, log_dir, session_id, log_level, shutdown_event, EXTRACTION_SETTINGS))
            process.start()
            processes.append(process)
            log.debug(Process.CREATED, message=f"Created worker process {i+1}/{process_count}", process_num=i+1, total_processes=process_count)

        for process in processes:
            process.join()

    except KeyboardInterrupt:
        log.warning(App.INTERRUPT, message="Ctrl-C received! Initiating graceful shutdown...")
        shutdown_event.set()

    except Exception as e:
        log.exception(App.CRITICAL_ERROR, message="A critical unexpected error occurred. Forcing shutdown...", error=str(e))
        shutdown_event.set()

    finally:
        log.info(App.SHUTDOWN, message="Shutdown sequence started...")
        
        shutdown_timeout = 10
        log.info(App.SHUTDOWN_WAIT, message=f"Waiting up to {shutdown_timeout}s for workers to finish current tasks...")
        
        for p in processes:
            p.join(timeout=shutdown_timeout / len(processes) if processes else 0)

        alive_procs = [p for p in processes if p.is_alive()]
        if alive_procs:
            log.warning(App.FORCE_QUIT, message=f"Terminating {len(alive_procs)} unresponsive worker processes.")
            for p in alive_procs:
                p.terminate()
                p.join() 
        
        cancelled_count = db_manager.cancel_active_tasks()
        if cancelled_count > 0:
            log.info(App.TASKS_CANCELLED, message=f"{cancelled_count} active tasks were marked as 'cancelled'.")

        end_real_time = time.monotonic()
        end_proc_time = os.times()
        
        session_real_time = end_real_time - start_real_time
        session_user_time = (end_proc_time.user - start_proc_time.user) + \
                            (end_proc_time.children_user - start_proc_time.children_user)
        session_sys_time = (end_proc_time.system - start_proc_time.system) + \
                           (end_proc_time.children_system - start_proc_time.children_system)
        
        final_counters = db_manager.get_session_counters()
        
        log.info(Extraction.SUMMARY,
                        message=(
                            f"Total extracted: {final_counters.get('extracted_count', 0)}, "
                            f"Errors: {final_counters.get('error_count', 0)}, "
                            f"Duplicates: {final_counters.get('duplicate_count', 0)}"
                        ),
                        extracted=final_counters.get('extracted_count', 0),
                        errors=final_counters.get('error_count', 0),
                        duplicates=final_counters.get('duplicate_count', 0),
                        real_time=f"{session_real_time:.2f}s",
                        user_time=f"{session_user_time:.2f}s",
                        sys_time=f"{session_sys_time:.2f}s"
        )

        db_manager.end_session(session_real_time, session_user_time, session_sys_time)
        db_manager.close()

        log.info(App.COMPLETE, message="Extraction process finished.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Multi-process archive extractor with password support.")
    parser.add_argument("-i", "--input", required=True, help="Input directory containing archive files.", type=validate_input_directory)
    parser.add_argument("-x", "--extracts-dir", help="Directory to save extracted files.", type=validate_directory)
    parser.add_argument("-p", "--passwords", help="Path to password list file (one password per line).", type=validate_readable_file)
    parser.add_argument("-t", "--processes", type=int, default=4, help=f"Number of processes to use (default: 4).")
    parser.add_argument("-l", "--log", help="Directory to save log files.", type=validate_directory)
    parser.add_argument("-f", "--force", action="store_true", help="Re-extract archives even if they were successfully extracted in previous runs.")
    parser.add_argument("--nested", action="store_true", help="Enable processing of nested archives.")
    parser.add_argument("--level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], help="Set log level (default: INFO)")
    parser.add_argument("--level-state", type=int, default=1, help="Maximum depth of archive layers to log and store in the database (default: 1).")
    parser.add_argument("--level-password", type=int, default=1, help="Maximum depth to try passwords on encrypted archives (default: 1).")
    parser.add_argument("--head-lines", type=int, default=100, help="Number of lines to read from archive list command (default: 100).")


    args = parser.parse_args()
    log_level = getattr(logging, args.level.upper(), logging.INFO)
    cli_command = " ".join([sys.executable] + sys.argv)
    main(args.input, args.processes, args.passwords, args.extracts_dir, args.log, log_level, args.force, cli_command=cli_command, level_state=args.level_state, level_password=args.level_password, process_nested=args.nested, head_lines=args.head_lines)