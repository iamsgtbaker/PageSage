"""
Database management for book indexing application
"""
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from typing import List, Tuple, Optional, Dict

# Required tables and their columns for database validation
REQUIRED_TABLES = {
    'terms': ['id', 'term', 'notes', 'created_at'],
    'page_references': ['id', 'term_id', 'book_number', 'page_start', 'page_end', 'created_at'],
    'books': ['id', 'book_number', 'book_name', 'page_count', 'created_at'],
    'settings': ['key', 'value'],
    'custom_properties': ['id', 'property_name', 'property_value', 'display_order', 'created_at'],
    'book_custom_properties': ['id', 'book_number', 'property_name', 'property_value', 'display_order', 'created_at'],
    'gap_exclusions': ['id', 'book_number', 'page_start', 'page_end', 'created_at']
}

# Largest book/page number accepted. Keeps typos and hostile input from
# producing absurd ranges or overflowing SQLite's integer type.
MAX_NUMBER = 1_000_000


def sanitize_db_name(index_name: str) -> str:
    """Convert index name to safe filename: 'My Index' -> 'index_My_Index.db'"""
    safe = re.sub(r'[^\w\s-]', '', str(index_name)).strip()
    safe = re.sub(r'\s', '_', safe)[:100]
    return f"index_{safe}.db"


def unique_path(directory: Path, filename: str, separator: str = '_') -> Path:
    """Return directory/filename, adding a numeric suffix if it is already taken"""
    path = directory / filename
    stem, suffix = path.stem, path.suffix
    counter = 2
    while path.exists():
        path = directory / f"{stem}{separator}{counter}{suffix}"
        counter += 1
    return path


class DatabaseManager:
    """Manages multiple database instances"""

    def __init__(self, databases_dir="databases"):
        self.databases_dir = Path(databases_dir)
        self.databases_dir.mkdir(exist_ok=True)
        self.cache = {}  # Cache for loaded database instances

    def resolve(self, db_name) -> Optional[Path]:
        """
        Return the path of an existing database, or None.
        Only bare .db filenames inside databases_dir are accepted, so a name
        such as '../../other.db' can never reach files elsewhere on disk.
        """
        if not isinstance(db_name, str) or not db_name.endswith('.db'):
            return None
        if '/' in db_name or '\\' in db_name or '\0' in db_name:
            return None
        path = self.databases_dir / db_name
        return path if path.is_file() else None

    def list_databases(self) -> List[Dict[str, str]]:
        """Discover all .db files and extract their index names"""
        databases = []

        for db_file in self.databases_dir.glob('*.db'):
            try:
                # Try to extract index name from database
                with closing(sqlite3.connect(str(db_file))) as conn:
                    result = conn.execute(
                        "SELECT value FROM settings WHERE key = 'index_name'"
                    ).fetchone()

                index_name = str(result[0]) if result else db_file.stem
                databases.append({
                    'db_name': db_file.name,
                    'index_name': index_name
                })
            except sqlite3.Error:
                # If can't read index name, use filename
                databases.append({
                    'db_name': db_file.name,
                    'index_name': db_file.stem
                })

        return sorted(databases, key=lambda x: x['index_name'])

    def validate_database(self, db_path: str) -> Tuple[bool, Optional[str], Optional[str]]:
        """
        Validate database has required schema
        Returns: (is_valid, index_name, error_message)
        """
        try:
            with closing(sqlite3.connect(db_path)) as conn:
                schema = conn.execute('SELECT type, name FROM sqlite_master').fetchall()

                # Page Sage never creates triggers or views. In a file from someone
                # else they could silently alter data, so refuse them.
                if any(kind in ('trigger', 'view') for kind, _ in schema):
                    return False, None, "Database contains unsupported triggers or views"

                tables = {name for kind, name in schema if kind == 'table'}
                missing_tables = set(REQUIRED_TABLES) - tables
                if missing_tables:
                    error = f"Database missing required tables: {', '.join(sorted(missing_tables))}"
                    return False, None, error

                for table, required_cols in REQUIRED_TABLES.items():
                    existing_cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                    missing_cols = set(required_cols) - existing_cols
                    if missing_cols:
                        error = f"Table '{table}' missing columns: {', '.join(sorted(missing_cols))}"
                        return False, None, error

                result = conn.execute(
                    "SELECT value FROM settings WHERE key = 'index_name'"
                ).fetchone()

            if not result:
                return False, None, "Database settings missing index_name"

            return True, str(result[0]), None

        except sqlite3.DatabaseError as e:
            return False, None, f"Database file is corrupted or invalid: {str(e)}"
        except Exception as e:
            return False, None, f"Unexpected error: {str(e)}"

    def get_database(self, db_name: str) -> 'IndexDatabase':
        """Load and return database instance (with caching)"""
        # Check cache first
        if db_name in self.cache:
            return self.cache[db_name]

        db_path = self.databases_dir / db_name

        # Create database instance
        db = IndexDatabase(str(db_path))
        self.cache[db_name] = db

        return db

    def rename_database(self, old_db_name: str, new_index_name: str) -> Tuple[bool, str, Optional[str]]:
        """
        Rename a database file to match the new index name.
        Returns: (success, new_db_name, error_message)
        """
        old_path = self.databases_dir / old_db_name
        if not old_path.exists():
            return False, old_db_name, "Database file not found"

        # Generate new filename from index name
        new_db_name = sanitize_db_name(new_index_name)
        new_path = self.databases_dir / new_db_name

        # If the filename hasn't changed, nothing to do
        if old_db_name == new_db_name:
            return True, old_db_name, None

        # Add a number suffix if another index already uses that filename
        new_path = unique_path(self.databases_dir, new_db_name)
        new_db_name = new_path.name

        # Remove from cache if present (to release any file handles)
        if old_db_name in self.cache:
            del self.cache[old_db_name]

        # Rename the file
        try:
            old_path.rename(new_path)
        except OSError as e:
            return False, old_db_name, f"Failed to rename file: {str(e)}"

        return True, new_db_name, None

    def import_database(self, uploaded_file) -> Tuple[bool, str, Optional[str]]:
        """
        Import uploaded .db file
        Returns: (success, db_name, error_message)
        """
        # The client's filename is never used to build a path
        fd, temp_name = tempfile.mkstemp(suffix='.upload', dir=str(self.databases_dir))
        os.close(fd)
        temp_path = Path(temp_name)

        try:
            uploaded_file.save(str(temp_path))

            # Validate database
            is_valid, index_name, error = self.validate_database(str(temp_path))

            if not is_valid:
                temp_path.unlink()  # Delete temp file
                return False, None, error

            # Never adopt an API key that came with someone else's file
            with closing(sqlite3.connect(str(temp_path))) as conn, conn:
                conn.execute("DELETE FROM settings WHERE key = 'ai_api_key'")

            # Move temp file to final location, adding a suffix if needed
            final_path = unique_path(self.databases_dir, sanitize_db_name(index_name))
            shutil.move(str(temp_path), str(final_path))

            return True, final_path.name, None

        except Exception as e:
            # Clean up temp file if it exists
            if temp_path.exists():
                temp_path.unlink()
            return False, None, f"Error importing database: {str(e)}"

    def archive_database(self, db_name: str) -> Tuple[bool, Optional[str]]:
        """
        Archive a database by moving it to the archive subfolder
        Returns: (success, error_message)
        """
        try:
            # Create archive directory if it doesn't exist
            archive_dir = self.databases_dir / 'archive'
            archive_dir.mkdir(exist_ok=True)

            # Source and destination paths
            source_path = self.databases_dir / db_name
            # Check if source exists
            if not source_path.exists():
                return False, f"Database {db_name} not found"

            # Handle duplicate names in archive
            dest_path = unique_path(archive_dir, db_name, '_archived_')

            # Move database to archive
            shutil.move(str(source_path), str(dest_path))

            # Remove from cache if present
            if db_name in self.cache:
                del self.cache[db_name]

            return True, None

        except Exception as e:
            return False, f"Error archiving database: {str(e)}"


class IndexDatabase:
    def __init__(self, db_path: str = "book_index.db"):
        self.db_path = db_path
        self.init_database()

    @contextmanager
    def _connect(self):
        """
        Open a connection as one transaction: commit on success, roll back on
        error, and always close (sqlite3's own context manager never closes).
        """
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            yield conn

    def init_database(self):
        """Initialize the database with required tables"""
        with self._connect() as conn:
            cursor = conn.cursor()
            
            # Create terms table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS terms (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    term TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    notes TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # Add notes column if it doesn't exist (for existing databases)
            cursor.execute("PRAGMA table_info(terms)")
            columns = [column[1] for column in cursor.fetchall()]
            if 'notes' not in columns:
                cursor.execute('ALTER TABLE terms ADD COLUMN notes TEXT DEFAULT ""')

            # Add AI enrichment columns if they don't exist
            if 'ai_description' not in columns:
                cursor.execute('ALTER TABLE terms ADD COLUMN ai_description TEXT')
            if 'is_tool' not in columns:
                cursor.execute('ALTER TABLE terms ADD COLUMN is_tool INTEGER')
            if 'ai_enriched_at' not in columns:
                cursor.execute('ALTER TABLE terms ADD COLUMN ai_enriched_at TIMESTAMP')

            # Create references table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS page_references (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    term_id INTEGER NOT NULL,
                    book_number INTEGER NOT NULL,
                    page_start INTEGER NOT NULL,
                    page_end INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (term_id) REFERENCES terms(id),
                    UNIQUE(term_id, book_number, page_start, page_end)
                )
            ''')
            
            # Create index for faster lookups
            cursor.execute('''
                CREATE INDEX IF NOT EXISTS idx_term_lookup
                ON terms(term COLLATE NOCASE)
            ''')

            # Create index for per-book queries (gap analysis, book deletion)
            cursor.execute('''
                CREATE INDEX IF NOT EXISTS idx_refs_book
                ON page_references(book_number, page_start, page_end)
            ''')

            # Create settings table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            ''')

            # Set default index name if not exists
            cursor.execute('SELECT value FROM settings WHERE key = ?', ('index_name',))
            if not cursor.fetchone():
                cursor.execute('INSERT INTO settings (key, value) VALUES (?, ?)',
                             ('index_name', 'Book Index'))

            # Create books table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS books (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_number TEXT NOT NULL UNIQUE,
                    book_name TEXT NOT NULL,
                    page_count INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # Create gap_exclusions table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS gap_exclusions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_number TEXT NOT NULL,
                    page_start INTEGER NOT NULL,
                    page_end INTEGER NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(book_number, page_start, page_end)
                )
            ''')

            # Create custom_properties table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS custom_properties (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    property_name TEXT NOT NULL,
                    property_value TEXT NOT NULL,
                    display_order INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # Create book_custom_properties table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS book_custom_properties (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_number INTEGER NOT NULL,
                    property_name TEXT NOT NULL,
                    property_value TEXT NOT NULL,
                    display_order INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (book_number) REFERENCES books(book_number)
                )
            ''')

            conn.commit()
    
    def parse_reference(self, ref_str: str) -> Tuple[int, int, Optional[int]]:
        """
        Parse reference string in format b:p or b:p-p
        Returns (book_number, page_start, page_end)
        """
        pattern = r'^(\d+):(\d+)(?:-(\d+))?$'
        match = re.match(pattern, ref_str.strip())
        
        if not match:
            raise ValueError(f"Invalid reference format: {ref_str}. Use b:p or b:p-p")
        
        book = int(match.group(1))
        page_start = int(match.group(2))
        page_end = int(match.group(3)) if match.group(3) else None
        
        if max(book, page_start, page_end or 0) > MAX_NUMBER:
            raise ValueError(f"Book and page numbers cannot exceed {MAX_NUMBER}")

        if page_end and page_end < page_start:
            raise ValueError(f"End page {page_end} cannot be less than start page {page_start}")
        
        return book, page_start, page_end
    
    def _add_entry(self, cursor: sqlite3.Cursor, term: str, reference: str) -> bool:
        """Add one entry inside an open transaction. Returns False if duplicate"""
        book, page_start, page_end = self.parse_reference(reference)
        term_id = self._get_or_create_term(cursor, term)

        # The UNIQUE constraint treats NULL page_end values as distinct, so it
        # does not catch duplicate single-page references. Check explicitly.
        if self._reference_exists(cursor, term_id, book, page_start, page_end):
            return False

        cursor.execute('''
            INSERT INTO page_references (term_id, book_number, page_start, page_end)
            VALUES (?, ?, ?, ?)
        ''', (term_id, book, page_start, page_end))

        # Remove any gap exclusions that overlap with this reference
        cursor.execute('''
            DELETE FROM gap_exclusions
            WHERE book_number = ? AND page_start <= ? AND page_end >= ?
        ''', (str(book), page_end or page_start, page_start))
        return True

    @staticmethod
    def _get_or_create_term(cursor: sqlite3.Cursor, term: str) -> int:
        cursor.execute('SELECT id FROM terms WHERE term = ? COLLATE NOCASE', (term,))
        result = cursor.fetchone()
        if result:
            return result[0]
        cursor.execute('INSERT INTO terms (term) VALUES (?)', (term,))
        return cursor.lastrowid

    @staticmethod
    def _reference_exists(cursor: sqlite3.Cursor, term_id: int, book: int,
                          page_start: int, page_end: Optional[int]) -> bool:
        cursor.execute('''
            SELECT 1 FROM page_references
            WHERE term_id = ? AND book_number = ? AND page_start = ? AND page_end IS ?
        ''', (term_id, book, page_start, page_end))
        return cursor.fetchone() is not None

    def add_entry(self, term: str, reference: str) -> bool:
        """
        Add an index entry
        Returns True if added, False if duplicate
        """
        with self._connect() as conn:
            return self._add_entry(conn.cursor(), term, reference)

    def add_entries(self, entries: List[Tuple[str, str]]) -> List[object]:
        """
        Add many (term, reference) pairs in one transaction.
        Returns one result per pair: True if added, False if duplicate, or the
        ValueError describing why the reference is invalid.
        """
        results = []
        with self._connect() as conn:
            cursor = conn.cursor()
            for term, reference in entries:
                try:
                    results.append(self._add_entry(cursor, term, reference))
                except ValueError as e:
                    results.append(e)
        return results

    @staticmethod
    def _format_reference(book: int, page_start: int, page_end: Optional[int]) -> str:
        return f"{book}:{page_start}-{page_end}" if page_end else f"{book}:{page_start}"

    def _group_entries(self, rows) -> List[Tuple[str, List[str]]]:
        """Group (term, book, page_start, page_end) rows by term, sorted by term"""
        entries = {}
        for term, book, page_start, page_end in rows:
            entries.setdefault(term, []).append(
                self._format_reference(book, page_start, page_end))
        return sorted(entries.items(), key=lambda x: x[0].lower())

    def get_all_entries(self) -> List[Tuple[str, List[str]]]:
        """
        Get all index entries grouped by term (terms with no references are omitted)
        Returns list of (term, [references])
        """
        with self._connect() as conn:
            return self._group_entries(conn.execute('''
                SELECT t.term, r.book_number, r.page_start, r.page_end
                FROM terms t
                JOIN page_references r ON t.id = r.term_id
                ORDER BY r.book_number, r.page_start
            '''))

    def get_recent_entries(self, limit: int = 5) -> List[Tuple[str, str, int]]:
        """
        Get most recently added entries
        Returns list of (term, reference, id) tuples, ordered by most recent first
        """
        with self._connect() as conn:
            cursor = conn.cursor()

            cursor.execute('''
                SELECT t.term, r.book_number, r.page_start, r.page_end, r.id
                FROM page_references r
                JOIN terms t ON t.id = r.term_id
                ORDER BY r.id DESC
                LIMIT ?
            ''', (limit,))

            results = cursor.fetchall()

            # Format as (term, reference, id)
            entries = []
            for term, book, page_start, page_end, ref_id in results:
                ref = self._format_reference(book, page_start, page_end)
                entries.append((term, ref, ref_id))

            return entries
    
    def delete_entry(self, term: str, reference: Optional[str] = None) -> bool:
        """
        Delete an entry. If reference is None, delete all references for the term.
        Returns True if something was deleted
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            
            # Get term ID
            cursor.execute('SELECT id FROM terms WHERE term = ? COLLATE NOCASE', (term,))
            result = cursor.fetchone()
            
            if not result:
                return False
            
            term_id = result[0]
            
            if reference:
                # Delete specific reference
                book, page_start, page_end = self.parse_reference(reference)
                cursor.execute('''
                    DELETE FROM page_references 
                    WHERE term_id = ? AND book_number = ? 
                    AND page_start = ? AND (page_end = ? OR (page_end IS NULL AND ? IS NULL))
                ''', (term_id, book, page_start, page_end, page_end))
            else:
                # Delete all references for this term
                cursor.execute('DELETE FROM page_references WHERE term_id = ?', (term_id,))
            
            deleted = cursor.rowcount > 0
            
            # Remove this term if it has no references left. Other terms are left
            # alone: some hold only notes and must survive this.
            cursor.execute('''
                DELETE FROM terms
                WHERE id = ? AND NOT EXISTS
                    (SELECT 1 FROM page_references WHERE term_id = terms.id)
            ''', (term_id,))
            
            conn.commit()
            return deleted
    
    def update_reference(self, term: str, old_reference: str, new_reference: str) -> bool:
        """
        Update a specific reference for a term
        Returns True if updated successfully
        """
        return self.move_reference(term, term, old_reference, new_reference)

    def move_reference(self, old_term: str, new_term: str,
                       old_reference: str, new_reference: str) -> bool:
        """
        Change a reference and/or the term it belongs to, as a single transaction.
        Returns False if the old reference does not exist.
        Raises ValueError if the new reference is invalid or the term already has it.
        """
        old_book, old_start, old_end = self.parse_reference(old_reference)
        book, page_start, page_end = self.parse_reference(new_reference)

        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT r.id, r.term_id FROM page_references r
                JOIN terms t ON t.id = r.term_id
                WHERE t.term = ? COLLATE NOCASE AND r.book_number = ?
                AND r.page_start = ? AND r.page_end IS ?
            ''', (old_term, old_book, old_start, old_end))
            row = cursor.fetchone()
            if not row:
                return False
            ref_id, old_term_id = row

            term_id = self._get_or_create_term(cursor, new_term)
            unchanged = (term_id, book, page_start, page_end) == (
                old_term_id, old_book, old_start, old_end)
            if unchanged:
                return True
            if self._reference_exists(cursor, term_id, book, page_start, page_end):
                if term_id == old_term_id:
                    raise ValueError(f"'{new_term}' already has reference {new_reference}")
                # Merging into a term that already has this reference
                cursor.execute('DELETE FROM page_references WHERE id = ?', (ref_id,))
            else:
                cursor.execute('''
                    UPDATE page_references
                    SET term_id = ?, book_number = ?, page_start = ?, page_end = ?
                    WHERE id = ?
                ''', (term_id, book, page_start, page_end, ref_id))

            # Remove the old term if that was its last reference
            cursor.execute('''
                DELETE FROM terms
                WHERE id = ? AND NOT EXISTS
                    (SELECT 1 FROM page_references WHERE term_id = terms.id)
            ''', (old_term_id,))
            return True

    def search_terms(self, pattern: str) -> List[Tuple[str, List[str]]]:
        """Search for terms matching a pattern (case-insensitive)"""
        with self._connect() as conn:
            return self._group_entries(conn.execute('''
                SELECT t.term, r.book_number, r.page_start, r.page_end
                FROM terms t
                JOIN page_references r ON t.id = r.term_id
                WHERE t.term LIKE ? COLLATE NOCASE
                ORDER BY r.book_number, r.page_start
            ''', (f'%{pattern}%',)))

    def update_notes(self, term: str, notes: str) -> bool:
        """
        Update notes for a term, creating the term if needed
        Returns True if updated successfully
        """
        self.update_notes_bulk([(term, notes)])
        return True

    def update_notes_bulk(self, items: List[Tuple[str, str]]) -> Tuple[int, int]:
        """
        Set notes for many (term, notes) pairs in one transaction
        Returns (terms_created, terms_updated)
        """
        created = updated = 0
        with self._connect() as conn:
            cursor = conn.cursor()
            for term, notes in items:
                cursor.execute(
                    'UPDATE terms SET notes = ? WHERE term = ? COLLATE NOCASE', (notes, term))
                if cursor.rowcount:
                    updated += 1
                else:
                    cursor.execute('INSERT INTO terms (term, notes) VALUES (?, ?)', (term, notes))
                    created += 1
        return created, updated

    def get_all_notes(self) -> List[Tuple[str, str]]:
        """
        Get all terms with notes
        Returns list of (term, notes) tuples, excluding empty notes
        """
        with self._connect() as conn:
            cursor = conn.cursor()

            cursor.execute('''
                SELECT term, notes
                FROM terms
                WHERE notes IS NOT NULL AND notes != ''
                ORDER BY term COLLATE NOCASE
            ''')

            return cursor.fetchall()

    def get_notes(self, term: str) -> Optional[str]:
        """
        Get notes for a specific term
        Returns notes string or None if term doesn't exist
        """
        with self._connect() as conn:
            cursor = conn.cursor()

            cursor.execute('SELECT notes FROM terms WHERE term = ? COLLATE NOCASE', (term,))
            result = cursor.fetchone()

            return result[0] if result else None

    def delete_notes(self, term: str) -> bool:
        """
        Delete notes for a term (sets to empty string)
        Returns True if successful
        """
        with self._connect() as conn:
            cursor = conn.cursor()

            cursor.execute('UPDATE terms SET notes = "" WHERE term = ? COLLATE NOCASE', (term,))
            updated = cursor.rowcount > 0
            conn.commit()

            # Clean up term if it has no references
            cursor.execute('''
                DELETE FROM terms
                WHERE term = ? COLLATE NOCASE
                AND notes = ""
                AND id NOT IN (SELECT DISTINCT term_id FROM page_references)
            ''', (term,))
            conn.commit()

            return updated

    def get_setting(self, key: str) -> Optional[str]:
        """
        Get a setting value by key
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT value FROM settings WHERE key = ?', (key,))
            result = cursor.fetchone()
            return result[0] if result else None

    def set_setting(self, key: str, value: str) -> bool:
        """
        Set a setting value
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = ?
            ''', (key, value, value))
            conn.commit()
            return True

    def export_copy(self) -> bytes:
        """
        Return a consistent copy of the database file for backup or sharing,
        without the stored AI API key.
        """
        fd, temp_name = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        try:
            with closing(sqlite3.connect(self.db_path)) as source, \
                    closing(sqlite3.connect(temp_name)) as copy:
                source.backup(copy)
                copy.execute("DELETE FROM settings WHERE key = 'ai_api_key'")
                copy.commit()
                copy.execute('VACUUM')  # Drop the deleted key from free pages too
            return Path(temp_name).read_bytes()
        finally:
            os.unlink(temp_name)

    def clear_all_data(self) -> bool:
        """
        Clear all entries and notes but keep settings and books
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM page_references')
            cursor.execute('DELETE FROM terms')
            conn.commit()
            return True

    def add_book(self, book_number: str, book_name: str, page_count: int) -> bool:
        """
        Add a new book
        Returns True if added, False if duplicate
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute('''
                    INSERT INTO books (book_number, book_name, page_count)
                    VALUES (?, ?, ?)
                ''', (book_number, book_name, page_count))
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def get_all_books(self) -> List[Tuple[str, str, int]]:
        """
        Get all books
        Returns list of (book_number, book_name, page_count)
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT book_number, book_name, page_count
                FROM books
                ORDER BY book_number
            ''')
            return cursor.fetchall()

    def update_book(self, old_number: str, book_number: str, book_name: str, page_count: int) -> bool:
        """
        Update a book
        Returns True if updated successfully
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE books
                SET book_number = ?, book_name = ?, page_count = ?
                WHERE book_number = ?
            ''', (book_number, book_name, page_count, old_number))
            updated = cursor.rowcount > 0
            conn.commit()
            return updated

    def get_book_reference_count(self, book_number: str) -> Tuple[int, int]:
        """
        Get count of references and exclusions for a book
        Returns (reference_count, exclusion_count)
        """
        with self._connect() as conn:
            cursor = conn.cursor()

            # Count page references
            cursor.execute('''
                SELECT COUNT(*) FROM page_references
                WHERE book_number = ?
            ''', (book_number,))
            ref_count = cursor.fetchone()[0]

            # Count gap exclusions
            cursor.execute('''
                SELECT COUNT(*) FROM gap_exclusions
                WHERE book_number = ?
            ''', (book_number,))
            exclusion_count = cursor.fetchone()[0]

            return (ref_count, exclusion_count)

    def delete_book(self, book_number: str) -> bool:
        """
        Delete a book and all associated references and exclusions
        Returns True if deleted
        """
        with self._connect() as conn:
            cursor = conn.cursor()

            # Delete all page references for this book
            cursor.execute('''
                DELETE FROM page_references
                WHERE book_number = ?
            ''', (book_number,))

            # Delete all gap exclusions for this book
            cursor.execute('''
                DELETE FROM gap_exclusions
                WHERE book_number = ?
            ''', (book_number,))

            # Clean up orphaned terms (terms with no references)
            cursor.execute('''
                DELETE FROM terms
                WHERE id NOT IN (SELECT DISTINCT term_id FROM page_references)
                AND (notes IS NULL OR notes = '')
            ''')

            # Delete the book itself
            cursor.execute('DELETE FROM books WHERE book_number = ?', (book_number,))
            deleted = cursor.rowcount > 0

            conn.commit()
            return deleted

    def get_gap_analysis(self) -> List[Tuple[str, str, int, List[str]]]:
        """
        Perform gap analysis for all books
        Returns list of (book_number, book_name, page_count, [gap_ranges], [excluded_ranges], term_count)
        """
        books = self.get_all_books()
        results = []

        with self._connect() as conn:
            for book_number, book_name, page_count in books:
                if not isinstance(page_count, int) or page_count <= 0:
                    # Include book but with empty gap analysis data
                    results.append((book_number, book_name, 0, [], [], 0))
                    continue

                references = conn.execute('''
                    SELECT DISTINCT page_start, COALESCE(NULLIF(page_end, 0), page_start)
                    FROM page_references
                    WHERE book_number = ?
                ''', (book_number,)).fetchall()

                term_count = conn.execute('''
                    SELECT COUNT(DISTINCT term_id) FROM page_references
                    WHERE book_number = ?
                ''', (book_number,)).fetchone()[0]

                exclusions = conn.execute('''
                    SELECT page_start, page_end FROM gap_exclusions
                    WHERE book_number = ?
                    ORDER BY page_start
                ''', (book_number,)).fetchall()

                gaps = self._find_gaps(references + exclusions, page_count)
                results.append((
                    book_number, book_name, page_count,
                    [self._format_range(*gap) for gap in gaps],
                    [self._format_range(*pages) for pages in exclusions],
                    term_count
                ))

        return results

    @staticmethod
    def _format_range(start: int, end: int) -> str:
        return str(start) if start == end else f"{start}-{end}"

    @staticmethod
    def _find_gaps(covered: List[Tuple[int, int]], page_count: int) -> List[Tuple[int, int]]:
        """
        Return the (start, end) page ranges in 1..page_count not in any covered range.
        Works on ranges rather than single pages, so cost depends on the number
        of references and not on how many pages they span.
        """
        gaps = []
        next_page = 1
        for start, end in sorted(covered):
            if start > page_count:
                break
            if end < start:
                continue
            if start > next_page:
                gaps.append((next_page, start - 1))
            next_page = max(next_page, end + 1)
        if next_page <= page_count:
            gaps.append((next_page, page_count))
        return gaps

    def add_gap_exclusion(self, book_number: str, page_start: int, page_end: int) -> bool:
        """
        Add a gap exclusion (pages to ignore in gap analysis)
        Returns True if added, False if duplicate
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute('''
                    INSERT INTO gap_exclusions (book_number, page_start, page_end)
                    VALUES (?, ?, ?)
                ''', (book_number, page_start, page_end))
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def remove_gap_exclusion(self, book_number: str, page_start: int, page_end: int) -> bool:
        """
        Remove a gap exclusion
        Returns True if deleted
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                DELETE FROM gap_exclusions
                WHERE book_number = ? AND page_start = ? AND page_end = ?
            ''', (book_number, page_start, page_end))
            deleted = cursor.rowcount > 0
            conn.commit()
            return deleted

    def get_gap_exclusions(self, book_number: str) -> List[Tuple[int, int]]:
        """
        Get all gap exclusions for a book
        Returns list of (page_start, page_end) tuples
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT page_start, page_end
                FROM gap_exclusions
                WHERE book_number = ?
                ORDER BY page_start
            ''', (book_number,))
            return cursor.fetchall()

    def add_custom_property(self, property_name: str, property_value: str) -> int:
        """
        Add a new custom property
        Returns the ID of the added property
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            # Get the next display order
            cursor.execute('SELECT COALESCE(MAX(display_order), -1) + 1 FROM custom_properties')
            next_order = cursor.fetchone()[0]

            cursor.execute('''
                INSERT INTO custom_properties (property_name, property_value, display_order)
                VALUES (?, ?, ?)
            ''', (property_name, property_value, next_order))
            conn.commit()
            return cursor.lastrowid

    def get_all_custom_properties(self) -> List[Tuple[int, str, str, int]]:
        """
        Get all custom properties ordered by display_order
        Returns list of (id, property_name, property_value, display_order) tuples
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, property_name, property_value, display_order
                FROM custom_properties
                ORDER BY display_order
            ''')
            return cursor.fetchall()

    def update_custom_property(self, property_id: int, property_name: str, property_value: str) -> bool:
        """
        Update an existing custom property
        Returns True if updated, False if not found
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE custom_properties
                SET property_name = ?, property_value = ?
                WHERE id = ?
            ''', (property_name, property_value, property_id))
            conn.commit()
            return cursor.rowcount > 0

    def delete_custom_property(self, property_id: int) -> bool:
        """
        Delete a custom property
        Returns True if deleted, False if not found
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM custom_properties WHERE id = ?', (property_id,))
            conn.commit()
            return cursor.rowcount > 0

    def reorder_custom_properties(self, property_ids: List[int]) -> bool:
        """
        Reorder custom properties based on the provided list of IDs
        The order in the list determines the new display_order
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            for order, property_id in enumerate(property_ids):
                cursor.execute('''
                    UPDATE custom_properties
                    SET display_order = ?
                    WHERE id = ?
                ''', (order, property_id))
            conn.commit()
            return True

    # Book Custom Properties Methods
    def add_book_custom_property(self, book_number: int, property_name: str, property_value: str) -> int:
        """
        Add a custom property for a specific book
        Returns the ID of the added property
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            # Get the next display order for this book
            cursor.execute(
                'SELECT COALESCE(MAX(display_order), -1) + 1 FROM book_custom_properties WHERE book_number = ?',
                (book_number,)
            )
            next_order = cursor.fetchone()[0]

            cursor.execute('''
                INSERT INTO book_custom_properties (book_number, property_name, property_value, display_order)
                VALUES (?, ?, ?, ?)
            ''', (book_number, property_name, property_value, next_order))
            conn.commit()
            return cursor.lastrowid

    def get_book_custom_properties(self, book_number: int) -> List[Tuple[int, str, str, int]]:
        """
        Get all custom properties for a specific book ordered by display_order
        Returns list of (id, property_name, property_value, display_order) tuples
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, property_name, property_value, display_order
                FROM book_custom_properties
                WHERE book_number = ?
                ORDER BY display_order
            ''', (book_number,))
            return cursor.fetchall()

    def get_all_book_custom_properties(self) -> Dict[str, List[Tuple[str, str]]]:
        """
        Get the custom properties of every book in one query
        Returns {book_number: [(property_name, property_value), ...]}
        """
        properties = {}
        with self._connect() as conn:
            for book_number, name, value in conn.execute('''
                SELECT b.book_number, p.property_name, p.property_value
                FROM books b
                JOIN book_custom_properties p ON p.book_number = b.book_number
                ORDER BY p.display_order
            '''):
                properties.setdefault(book_number, []).append((name, value))
        return properties

    def update_book_custom_property(self, property_id: int, property_name: str, property_value: str) -> bool:
        """
        Update a book custom property
        Returns True if updated, False if not found
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE book_custom_properties
                SET property_name = ?, property_value = ?
                WHERE id = ?
            ''', (property_name, property_value, property_id))
            conn.commit()
            return cursor.rowcount > 0

    def delete_book_custom_property(self, property_id: int) -> bool:
        """
        Delete a book custom property
        Returns True if deleted, False if not found
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM book_custom_properties WHERE id = ?', (property_id,))
            conn.commit()
            return cursor.rowcount > 0

    def reorder_book_custom_properties(self, book_number: int, property_ids: List[int]) -> bool:
        """
        Reorder custom properties for a book based on the provided list of IDs
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            for order, property_id in enumerate(property_ids):
                cursor.execute('''
                    UPDATE book_custom_properties
                    SET display_order = ?
                    WHERE id = ? AND book_number = ?
                ''', (order, property_id, book_number))
            conn.commit()
            return True

    def delete_book_custom_properties(self, book_number: int) -> bool:
        """
        Delete all custom properties for a book (used when deleting a book)
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM book_custom_properties WHERE book_number = ?', (book_number,))
            conn.commit()
            return True

    def get_all_terms_for_enrichment(self) -> List[Tuple[int, str, Optional[str], Optional[int]]]:
        """
        Get all terms for AI enrichment
        Returns list of (id, term, ai_description, is_tool) tuples
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, term, ai_description, is_tool
                FROM terms
                ORDER BY term COLLATE NOCASE
            ''')
            return cursor.fetchall()

    def get_unenriched_terms(self) -> List[Tuple[int, str]]:
        """
        Get terms that haven't been enriched yet
        Returns list of (id, term) tuples
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, term
                FROM terms
                WHERE ai_description IS NULL
                ORDER BY term COLLATE NOCASE
            ''')
            return cursor.fetchall()

    def get_terms_without_notes(self) -> List[Tuple[int, str]]:
        """
        Get terms that don't have notes
        Returns list of (id, term) tuples
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, term
                FROM terms
                WHERE notes IS NULL OR notes = ''
                ORDER BY term COLLATE NOCASE
            ''')
            return cursor.fetchall()

    def update_term_ai_data(self, term_id: int, description: str, is_tool: bool) -> bool:
        """
        Update AI enrichment data for a term
        Returns True if updated successfully
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE terms
                SET ai_description = ?, is_tool = ?, ai_enriched_at = CURRENT_TIMESTAMP
                WHERE id = ?
            ''', (description, 1 if is_tool else 0, term_id))
            conn.commit()
            return cursor.rowcount > 0

    def clear_term_ai_data(self, term_id: int) -> bool:
        """
        Clear AI enrichment data for a term
        Returns True if updated successfully
        """
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE terms
                SET ai_description = NULL, is_tool = NULL, ai_enriched_at = NULL
                WHERE id = ?
            ''', (term_id,))
            conn.commit()
            return cursor.rowcount > 0
