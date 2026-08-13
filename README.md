
# Multi-process Archive Extractor (Linux)

This tool is a multi-process archive extractor designed for Linux, supporting **ZIP, RAR, and 7z** formats. It efficiently handles password-protected, multi-part, and nested archives. Key features include comprehensive logging, command-line controls, SQLite database tracking for history and duplicate detection, and automated password attempts from a provided list.

## Features

* **Multi-process extraction** for significant performance gains on multi-core systems.
* Supports **ZIP, RAR, and 7z** formats, including complex multi-part archives.
* **Password-protected archive support** with automatic testing of passwords from a user-provided list.
* **Robust database tracking** using SQLite to maintain a history of all extraction attempts, statuses, and performance metrics.
* **Intelligent duplicate detection** using SHA-256 hashing to avoid re-processing known files, unless forced.
* **Force mode** to override duplicate checks and re-extract archives.
* **Recursive nested archive extraction** with automatic cleanup of intermediate files.
* **Advanced logging** with dual human-readable (.log) and structured JSON (.jsonl) outputs for each session. Features include log rotation and multiple verbosity levels.
* **Real-time progress tracking** and detailed session management.
* **Sophisticated error handling** that classifies issues (e.g., corruption, password failure) and treats non-fatal problems (like "File name too long") as warnings without failing the entire extraction.

## Requirements

* **Python 3.7+**
* **7-Zip** command-line tool (`7z`) available in your system's PATH.
* **UnRAR** command-line tool (`unrar`) available in your system's PATH.

### Required Python Packages

Install these packages using pip, as listed in `requirements.txt`:
```bash
pip install structlog
````

## Setup

1.  **Install Python 3.7 or newer**

      * Most modern Linux distributions come with Python pre-installed. Verify your version:
        ```bash
        python3 --version
        ```
      * If needed, install it (e.g., on Debian/Ubuntu):
        ```bash
        sudo apt update && sudo apt install python3 python3-pip
        ```

2.  **Install 7-Zip and UnRAR**

      * On Debian/Ubuntu:
        ```bash
        sudo apt update && sudo apt install p7zip-full unrar
        ```
      * On Fedora/CentOS:
        ```bash
        sudo dnf install p7zip p7zip-plugins unrar
        ```
      * On Arch Linux:
        ```bash
        sudo pacman -S p7zip unrar
        ```
      * Verify the installation by running `7z` and `unrar` in your terminal.

3.  **Install Python Dependencies**

      * Navigate to the script directory and use the `requirements.txt` file:
        ```bash
        pip3 install -r requirements.txt
        ```


## Usage

The script is run from the command line with the input folder as a required argument.

```bash
python3 script.py -i <input_folder> [OPTIONS]
```

### Command-line Arguments

| Argument | Short | Description | Default |
| --- | --- | --- | --- |
| `--input` | `-i` | Input directory containing archive files. | |
| `--extracts-dir`| `-x` | Directory to save extracted files. | Alongside archives |
| `--passwords` | `-p` | Path to a text file containing one password per line. | |
| `--processes` | `-t` | Number of concurrent processes to use. | 4 |
| `--log` | `-l` | Directory to save log files. | `logs/` in script dir |
| `--force` | `-f` | Re-extract archives even if they were successfully processed before. | False |
| `--nested`| | Enable processing of nested archives found inside other archives. | False |
| `--level` | | Set the logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). | `INFO` |
| `--level-state`| | Max depth of archives to record in the database. | 1 |
| `--level-password`| | Max depth to attempt password-cracking on encrypted archives. | 1 |
| `--head-lines`| | Number of lines to read from the archive list command. | 100 |

### Examples

  * **Standard extraction with 8 processes and a password list:**

    ```bash
    python3 script.py -i /home/user/archives -p passwords.txt -x /home/user/extracted -t 8
    ```

  * **Run with detailed debug logging:**

    ```bash
    python3 script.py -i /home/user/archives -p passwords.txt -x /home/user/extracted --level DEBUG
    ```

  * **Force re-extraction of all archives, including nested ones up to 2 levels deep:**

    ```bash
    python3 script.py -i /home/user/archives -p passwords.txt -x /home/user/extracted -f --nested --level-state 2
    ```


## Database Features

The script creates and maintains an SQLite database (`extraction_history.db`) to provide persistence and tracking across runs. Its key functions include:

  * **Session Management**: Each run is a new session, logging start/end times and summary statistics.
  * **Extraction History**: Every extraction attempt is recorded with its file hash, status (success, failure, cancelled), timing, and any warnings.
  * **Duplicate Detection**: Prevents re-processing files that have already been handled in a previous session, unless `--force` is used.
  * **Password Tracking**: Securely logs which password was used for a successful extraction.


## Logging System

The logging system is designed for both human readability and machine parsing.

  * **Dual-Format Logging**: For each session, it generates a human-friendly `.log` file and a structured `.jsonl` file, ideal for analysis.
  * **Log Rotation**: Log files are automatically rotated when they reach 10MB to prevent them from growing too large.
  * **Contextual Information**: Logs include rich context like process IDs, session IDs, file paths, and hashes to simplify debugging.


## Output Structure

By default, extracted files are placed in a sub-folder named after the archive file.

```
<extracts-dir>/
├── my_archive.rar/
│   ├── file1.txt
│   └── picture.jpg
├── another_archive.zip/
│   └── content.doc
│   └── nested_archive.rar.file/
|       |__ other files...
└── ...
```