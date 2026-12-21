"""
Web interface for Book Index application
"""
from flask import Flask, abort, jsonify, render_template, request, send_file, session
from werkzeug.exceptions import HTTPException
from database import IndexDatabase, DatabaseManager, sanitize_db_name, unique_path
from formatter import IndexFormatter, csv_escape, csv_unescape
import ai_keys
from pathlib import Path
from urllib.parse import urlsplit
from datetime import datetime
import csv
import io
import json
import os
import re
import shutil

# Port 5000 is taken by AirPlay Receiver (ControlCenter) on macOS, so avoid it.
HOST = '127.0.0.1'
PORT = int(os.environ.get('PAGESAGE_PORT', 5757))

DEFAULT_COLOR = '#87AE73'
ANTHROPIC_MODEL = 'claude-haiku-5-5'
OPENAI_MODEL = 'gpt-4o-mini'

app = Flask(__name__)
app.secret_key = os.environ.get('FLASK_SECRET_KEY') or os.urandom(24)
app.config.update(
    MAX_CONTENT_LENGTH=64 * 1024 * 1024,  # Largest accepted upload
    SESSION_COOKIE_SAMESITE='Lax',
)

# Initialize database manager
db_manager = DatabaseManager()
formatter = IndexFormatter()

# No inline scripts: handlers are attached in script.js from data-click attributes.
# Inline styles are still allowed because the templates use style attributes.
CONTENT_SECURITY_POLICY = '; '.join([
    "default-src 'self'",
    "script-src 'self' https://cdn.jsdelivr.net/npm/apexcharts@8.10.1/",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])


@app.before_request
def reject_foreign_requests():
    """
    Page Sage has no login, so make sure requests come from its own page.
    The Host check stops DNS rebinding; the Origin and Sec-Fetch-Site checks stop
    other websites open in the same browser from changing data.
    """
    if urlsplit(f'//{request.host}').hostname not in ('127.0.0.1', 'localhost', '::1'):
        abort(403, 'Unrecognized host')

    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        origin = request.headers.get('Origin')
        if origin and origin != f'{request.scheme}://{request.host}':
            abort(403, 'Cross-site request blocked')
        if request.headers.get('Sec-Fetch-Site', 'same-origin') not in ('same-origin', 'none'):
            abort(403, 'Cross-site request blocked')


@app.after_request
def add_security_headers(response):
    response.headers['Content-Security-Policy'] = CONTENT_SECURITY_POLICY
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    if request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response


@app.errorhandler(HTTPException)
def handle_http_error(error):
    """Return errors from the API as JSON, which is what the frontend expects"""
    if request.path.startswith('/api/'):
        return jsonify({'error': error.description}), error.code
    return error


def json_body():
    """Return the request's JSON object, or fail with a 400"""
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400, 'Expected a JSON object')
    return data


def text_field(data, name):
    """Return a request field as stripped text ('' if missing)"""
    value = data.get(name)
    return '' if value is None else str(value).strip()


def read_csv(text, header):
    """
    Yield (line_number, cells) for pasted CSV, skipping blank lines and a header
    row whose second column is one of `header`. Text that is not valid CSV, such
    as a stray quotation mark, is split on commas line by line instead.
    """
    try:
        reader = csv.reader(io.StringIO(text), strict=True)
        rows = [(reader.line_num, row) for row in reader]
    except csv.Error:
        rows = [(n, line.split(',')) for n, line in enumerate(text.splitlines(), 1)]

    # Keep spaces in the other cells: they may be parts of one unquoted note
    rows = [(n, [csv_unescape(row[0].strip()), *map(csv_unescape, row[1:])])
            for n, row in rows if any(cell.strip() for cell in row)]
    if rows and len(rows[0][1]) == 2:
        first, second = (cell.strip().lower() for cell in rows[0][1])
        if first == 'term' and second in header:
            rows = rows[1:]
    return rows


def require_db():
    """Get the active database, or fail with a 400 if no index exists yet"""
    db = get_current_db()
    if db is None:
        abort(400, 'No index exists yet. Create or import one first.')
    return db


def get_color(db):
    """Get the color scheme, ignoring malformed values from imported files"""
    color = db.get_setting('color_scheme')
    return color if is_hex_color(color) else DEFAULT_COLOR


def is_hex_color(value):
    return isinstance(value, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', value) is not None


def safe_filename(name):
    return re.sub(r'[^\w\s-]', '', name).strip().replace(' ', '_') or 'index'


def get_current_db():
    """Get the active database for the current session. Returns None if no database exists."""
    db_name = session.get('active_database', None)

    # Check if the session's database actually exists
    if db_name:
        if db_manager.resolve(db_name) is None:
            # Session has stale reference - clear it
            db_name = None
            session.pop('active_database', None)

    if not db_name:
        # First run: check for legacy database
        legacy_path = Path('book_index.db')
        if legacy_path.exists():
            # Migrate legacy database
            migrate_legacy_database()
            db_name = session.get('active_database')
        else:
            # Check if any databases exist
            databases = db_manager.list_databases()
            if databases:
                # Use the first available database
                db_name = databases[0]['db_name']
                session['active_database'] = db_name
            else:
                # No databases exist - don't create one automatically
                return None

    if not db_name:
        return None

    return db_manager.get_database(db_name)


def migrate_legacy_database():
    """Migrate existing book_index.db to databases/ directory"""
    legacy_path = Path('book_index.db')
    if not legacy_path.exists():
        return

    try:
        # Read index name from legacy database
        legacy_db = IndexDatabase(str(legacy_path))
        index_name = legacy_db.get_setting('index_name') or 'Book Index'

        # Copy to a new file, never over an existing index of the same name
        new_path = unique_path(db_manager.databases_dir, sanitize_db_name(index_name))
        shutil.copy2(str(legacy_path), str(new_path))

        # Rename the legacy file so it is only migrated once
        backup_path = unique_path(Path('.'), 'book_index.db.bak')
        legacy_path.rename(backup_path)

        # Set as active database
        session['active_database'] = new_path.name

        print(f"Migrated legacy database to {new_path}")
        print(f"Legacy database backed up to {backup_path}")
    except Exception as e:
        print(f"Error migrating legacy database: {e}")
        # Don't set any default - let user create via Get Started modal

@app.route('/')
def index():
    """Main page"""
    return render_template('index.html')


# Setup Check API Endpoint

@app.route('/api/needs-setup', methods=['GET'])
def needs_setup():
    """Check if the app needs initial setup (no databases exist)"""
    databases = db_manager.list_databases()
    return jsonify({
        'needs_setup': len(databases) == 0
    })


# Database Management API Endpoints

@app.route('/api/databases/list', methods=['GET'])
def list_databases():
    """List all available databases"""
    databases = db_manager.list_databases()
    active_db = session.get('active_database', None)
    return jsonify({
        'databases': databases,
        'active': active_db
    })


@app.route('/api/databases/switch', methods=['POST'])
def switch_database():
    """Switch active database"""
    data = json_body()
    db_name = data.get('db_name')

    if not db_name:
        return jsonify({'error': 'Database name required'}), 400

    # Validate database exists
    if db_manager.resolve(db_name) is None:
        return jsonify({'error': 'Database not found'}), 404

    # Switch session database
    session['active_database'] = db_name

    # Get index name for response
    db = db_manager.get_database(db_name)
    index_name = db.get_setting('index_name') or 'Book Index'

    return jsonify({
        'success': True,
        'message': f'Switched to {index_name}',
        'index_name': index_name
    })


@app.route('/api/databases/import', methods=['POST'])
def import_database():
    """Import a .db file"""
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400

    file = request.files['file']

    if not (file.filename or '').endswith('.db'):
        return jsonify({'error': 'File must be a .db file'}), 400

    success, db_name, error = db_manager.import_database(file)

    if not success:
        return jsonify({'error': error}), 400

    return jsonify({
        'success': True,
        'db_name': db_name,
        'message': 'Database imported successfully'
    })


@app.route('/api/databases/create', methods=['POST'])
def create_database():
    """Create a new database, optionally with its first book, and switch to it"""
    data = json_body()
    index_name = text_field(data, 'index_name') or 'Book Index'
    book_number = text_field(data, 'book_number')
    book_name = text_field(data, 'book_name')

    # Check the book before creating anything, so a mistake leaves no empty index
    if bool(book_number) != bool(book_name):
        return jsonify({'error': 'Book number and name are both required'}), 400
    try:
        page_count = int(text_field(data, 'book_pages') or 0)
    except ValueError:
        return jsonify({'error': 'Page count must be a number'}), 400

    db_path = unique_path(db_manager.databases_dir, sanitize_db_name(index_name))
    db_name = db_path.name

    # Create new database
    new_db = IndexDatabase(str(db_path))
    new_db.set_setting('index_name', index_name)
    if book_number:
        new_db.add_book(book_number, book_name, page_count)

    session['active_database'] = db_name

    return jsonify({
        'success': True,
        'db_name': db_name,
        'message': f'Created new index: {index_name}'
    })


@app.route('/api/databases/load-demo', methods=['POST'])
def load_demo_database():
    """Load the demo database"""
    demo_path = Path(app.root_path) / 'demo' / 'demo_index.db'

    if not demo_path.exists():
        return jsonify({'error': 'Demo database not found'}), 404

    # Copy demo to databases folder with unique name
    db_path = unique_path(db_manager.databases_dir, 'index_CISSP_Study_Guide.db')
    db_name = db_path.name

    try:
        shutil.copy(str(demo_path), str(db_path))
        session['active_database'] = db_name

        return jsonify({
            'success': True,
            'db_name': db_name,
            'message': 'Demo index loaded successfully'
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/databases/archive', methods=['POST'])
def archive_database():
    """Archive the current database"""
    db_name = session.get('active_database')

    if not db_name:
        return jsonify({'error': 'No active database'}), 400

    # Archive the database
    success, error = db_manager.archive_database(db_name)

    if not success:
        return jsonify({'error': error}), 400

    # Clear session and switch to another database if available
    session.pop('active_database', None)

    # Get list of remaining databases
    databases = db_manager.list_databases()

    if databases:
        # Switch to first available database
        session['active_database'] = databases[0]['db_name']
        return jsonify({
            'success': True,
            'message': f'Index archived successfully',
            'switched_to': databases[0]['index_name'],
            'new_db_name': databases[0]['db_name']
        })
    else:
        # No databases left - don't create a default one
        return jsonify({
            'success': True,
            'message': f'Index archived successfully. Create a new index to continue.',
            'switched_to': None,
            'new_db_name': None,
            'needs_setup': True
        })


@app.route('/api/entries', methods=['GET'])
def get_entries():
    """Get all entries"""
    db = get_current_db()
    if db is None:
        return jsonify({'entries': []})
    entries = db.get_all_entries()
    return jsonify({
        'entries': [{'term': term, 'references': refs} for term, refs in entries]
    })

@app.route('/api/entries/recent', methods=['GET'])
def get_recent_entries():
    """Get most recent entries"""
    db = get_current_db()
    if db is None:
        return jsonify({'entries': []})
    limit = max(1, min(request.args.get('limit', 5, type=int), 500))
    entries = db.get_recent_entries(limit)
    return jsonify({
        'entries': [{'term': term, 'reference': ref, 'id': ref_id} for term, ref, ref_id in entries]
    })

@app.route('/api/add', methods=['POST'])
def add_entry():
    """Add a new entry"""
    db = require_db()
    data = json_body()
    term = text_field(data, 'term')
    reference = text_field(data, 'reference')
    notes = text_field(data, 'notes')

    if not term or not reference:
        return jsonify({'error': 'Term and reference are required'}), 400

    try:
        added = db.add_entry(term, reference)

        # Update notes if provided
        notes_added = False
        if notes:
            db.update_notes(term, notes)
            notes_added = True

        if added:
            # Build message based on what was added
            if notes_added:
                message = f"Added reference and note for '{term}' → {reference}"
            else:
                message = f"Added reference '{term}' → {reference}"
            return jsonify({'success': True, 'message': message})
        else:
            return jsonify({'success': False, 'message': 'Duplicate entry (already exists)'}), 409
    except ValueError as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/search', methods=['GET'])
def search_entries():
    """Search for entries"""
    db = require_db()
    pattern = request.args.get('q', '')
    if not pattern:
        return jsonify({'entries': []})

    entries = db.search_terms(pattern)
    return jsonify({
        'entries': [{'term': term, 'references': refs} for term, refs in entries]
    })

@app.route('/api/delete', methods=['POST'])
def delete_entry():
    """Delete an entry"""
    db = require_db()
    data = json_body()
    term = text_field(data, 'term')
    reference = text_field(data, 'reference') or None

    if not term:
        return jsonify({'error': 'Term is required'}), 400

    try:
        deleted = db.delete_entry(term, reference)
        if deleted:
            if reference:
                msg = f"Deleted '{term}' → {reference}"
            else:
                msg = f"Deleted all references for '{term}'"
            return jsonify({'success': True, 'message': msg})
        else:
            return jsonify({'error': 'Entry not found'}), 404
    except ValueError as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/update', methods=['POST'])
def update_entry():
    """Update a reference"""
    db = require_db()
    data = json_body()
    term = text_field(data, 'term')
    old_term = text_field(data, 'old_term')
    old_reference = text_field(data, 'old_reference')
    new_reference = text_field(data, 'new_reference')

    # If old_term not provided, assume term hasn't changed
    if not old_term:
        old_term = term

    if not term or not old_reference or not new_reference:
        return jsonify({'error': 'Term, old reference, and new reference are required'}), 400

    try:
        if not db.move_reference(old_term, term, old_reference, new_reference):
            return jsonify({'error': 'Reference not found'}), 404

        if old_term.lower() != term.lower():
            message = f"Moved '{old_term}' → '{term}': {old_reference} → {new_reference}"
        else:
            message = f"Updated '{term}': {old_reference} → {new_reference}"

        return jsonify({'success': True, 'message': message})
    except ValueError as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/import', methods=['POST'])
def import_csv():
    """Import entries from CSV data"""
    db = require_db()
    data = json_body()
    csv_data = text_field(data, 'csv_data')

    if not csv_data:
        return jsonify({'error': 'No CSV data provided'}), 400

    pending = []  # (line_num, term, reference)
    errors = []

    for line_num, parts in read_csv(csv_data, ('references', 'reference')):
        if len(parts) < 2:
            errors.append(f"Line {line_num}: Invalid format (expected: term,reference1,reference2,...)")
            continue

        term = parts[0]
        # One cell can hold several references, as it does in exported files
        references = [ref.strip() for ref in ','.join(parts[1:]).split(',')]

        if not term:
            errors.append(f"Line {line_num}: Missing term")
            continue

        if not any(references):
            errors.append(f"Line {line_num}: Missing references")
            continue

        pending.extend((line_num, term, ref) for ref in references if ref)

    results = db.add_entries([(term, ref) for _, term, ref in pending])
    imported = sum(result is True for result in results)
    skipped = sum(result is False for result in results)
    errors.extend(
        f"Line {line_num} (ref: {ref}): {result}"
        for (line_num, _, ref), result in zip(pending, results)
        if isinstance(result, ValueError)
    )

    return jsonify({
        'success': True,
        'message': f'Import complete: {imported} imported, {skipped} skipped (duplicates), {len(errors)} errors',
        'imported': imported,
        'skipped': skipped,
        'errors': errors
    })

@app.route('/api/import/notes', methods=['POST'])
def import_notes():
    """Import notes from CSV data"""
    db = require_db()
    data = json_body()
    csv_data = text_field(data, 'csv_data')

    if not csv_data:
        return jsonify({'error': 'No CSV data provided'}), 400

    pending = []  # (term, note)
    errors = []

    for line_num, parts in read_csv(csv_data, ('notes', 'note', 'description')):
        if len(parts) < 2:
            errors.append(f"Line {line_num}: Invalid format (expected: term,note)")
            continue

        # An unquoted note may contain commas, so everything after the term is the note
        term = parts[0]
        note = ','.join(parts[1:]).strip()

        if not term:
            errors.append(f"Line {line_num}: Missing term")
            continue

        if not note:
            errors.append(f"Line {line_num}: Missing note")
            continue

        pending.append((term, note))

    imported, updated = db.update_notes_bulk(pending)

    return jsonify({
        'success': True,
        'message': f'Import complete: {imported} new terms, {updated} updated, {len(errors)} errors',
        'imported': imported,
        'skipped': updated,  # Using 'skipped' field to show updated count for compatibility
        'errors': errors
    })

@app.route('/api/notes', methods=['GET'])
def get_notes():
    """Get all notes"""
    db = get_current_db()
    if db is None:
        return jsonify({'notes': []})
    notes = db.get_all_notes()
    return jsonify({
        'notes': [{'term': term, 'notes': note} for term, note in notes]
    })

@app.route('/api/notes/update', methods=['POST'])
def update_notes():
    """Update notes for a term"""
    db = require_db()
    data = json_body()
    term = text_field(data, 'term')
    notes = text_field(data, 'notes')

    if not term:
        return jsonify({'error': 'Term is required'}), 400

    try:
        db.update_notes(term, notes)
        return jsonify({'success': True, 'message': f"Updated notes for '{term}'"})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/notes/delete', methods=['POST'])
def delete_notes():
    """Delete notes for a term"""
    db = require_db()
    data = json_body()
    term = text_field(data, 'term')

    if not term:
        return jsonify({'error': 'Term is required'}), 400

    try:
        deleted = db.delete_notes(term)
        if deleted:
            return jsonify({'success': True, 'message': f"Deleted notes for '{term}'"})
        else:
            return jsonify({'error': 'Notes not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 400

def selected_book():
    """Return the ?book= filter as text, or None when exporting every book"""
    book = request.args.get('book', '')
    if not book:
        return None
    if not book.isdecimal():
        abort(400, 'Invalid book number')
    return str(int(book))


def export_metadata(db, book):
    """Gather the index details shown on an export's cover page"""
    properties = db.get_all_book_custom_properties()
    return {
        'index_name': str(db.get_setting('index_name') or 'Book Index'),
        'color_scheme': get_color(db),
        'books': [
            {
                'book_number': number,
                'book_name': name,
                'page_count': pages,
                'metadata': [{'name': n, 'value': v} for n, v in properties.get(number, [])]
            }
            for number, name, pages in db.get_all_books()
            if book is None or str(number) == book
        ],
        'custom_properties': [
            {'name': p[1], 'value': p[2]} for p in db.get_all_custom_properties()
        ],
        'single_book': book is not None
    }


def send_export(content, index_name, suffix, extension, mimetype):
    """Send str or bytes as a download, straight from memory"""
    if isinstance(content, str):
        content = content.encode('utf-8')
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    return send_file(io.BytesIO(content),
                     mimetype=mimetype,
                     as_attachment=True,
                     download_name=f'{safe_filename(index_name)}{suffix}_{timestamp}.{extension}')


def render_binary(render, items, package):
    """Run a formatter that writes a binary file and return the bytes"""
    if not items:
        abort(400, 'There is nothing to export')
    output = io.BytesIO()
    if not render(output):
        abort(500, f'Export failed. Install {package}: pip install {package}')
    return output.getvalue()


XLSX_MIMETYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


@app.route('/api/notes/export/<format_type>')
def export_notes(format_type):
    """Export notes in specified format"""
    db = require_db()
    book = selected_book()
    notes = db.get_all_notes()
    metadata = export_metadata(db, book)

    if book is not None:
        # Only include terms with references in the selected book
        terms_in_book = {
            term.lower() for term, references in db.get_all_entries()
            if any(ref.startswith(f"{book}:") for ref in references)
        }
        notes = [(term, note) for term, note in notes if term.lower() in terms_in_book]

    if format_type == 'txt':
        content, extension, mimetype = formatter.format_notes_text(notes), 'txt', 'text/plain'
    elif format_type == 'csv':
        content, extension, mimetype = formatter.format_notes_csv(notes), 'csv', 'text/csv'
    elif format_type == 'markdown':
        content, extension, mimetype = formatter.format_notes_markdown(notes), 'md', 'text/markdown'
    elif format_type == 'latex':
        content, extension, mimetype = formatter.format_notes_latex(notes), 'tex', 'text/plain'
    elif format_type == 'pdf':
        content = render_binary(
            lambda out: formatter.format_notes_pdf(notes, out, metadata), notes, 'reportlab')
        extension, mimetype = 'pdf', 'application/pdf'
    elif format_type == 'excel':
        content = render_binary(
            lambda out: formatter.format_notes_excel(notes, out), notes, 'openpyxl')
        extension, mimetype = 'xlsx', XLSX_MIMETYPE
    else:
        return jsonify({'error': 'Invalid format type'}), 400

    suffix = f'_Book{book}_notes' if book else '_notes'
    return send_export(content, metadata['index_name'], suffix, extension, mimetype)


@app.route('/api/export/<format_type>')
def export_index(format_type):
    """Export index in specified format"""
    db = require_db()
    book = selected_book()
    entries = db.get_all_entries()
    metadata = export_metadata(db, book)

    if book is not None:
        # Keep only this book's references, as "page" rather than "book:page"
        prefix = f"{book}:"
        filtered = (
            (term, [ref[len(prefix):] for ref in references if ref.startswith(prefix)])
            for term, references in entries
        )
        entries = [(term, references) for term, references in filtered if references]

    if format_type == 'latex':
        content, extension, mimetype = formatter.format_latex_style(entries, metadata), 'tex', 'text/plain'
    elif format_type == 'markdown':
        content, extension, mimetype = formatter.format_markdown(entries, metadata), 'md', 'text/markdown'
    elif format_type == 'csv':
        content, extension, mimetype = formatter.format_csv(entries, metadata), 'csv', 'text/csv'
    elif format_type == 'pdf':
        content = render_binary(
            lambda out: formatter.format_pdf(entries, out, metadata), entries, 'reportlab')
        extension, mimetype = 'pdf', 'application/pdf'
    elif format_type == 'excel':
        content = render_binary(
            lambda out: formatter.format_excel(entries, out, metadata), entries, 'openpyxl')
        extension, mimetype = 'xlsx', XLSX_MIMETYPE
    else:  # plain
        content, extension, mimetype = formatter.format_plain_text(entries, metadata), 'txt', 'text/plain'

    suffix = f'_Book{book}' if book else ''
    return send_export(content, metadata['index_name'], suffix, extension, mimetype)

@app.route('/api/settings', methods=['GET'])
def get_settings():
    """Get all settings"""
    db = get_current_db()
    if db is None:
        # No database yet - return defaults
        return jsonify({
            'index_name': 'Book Index',
            'color_scheme': DEFAULT_COLOR,
            'no_database': True
        })
    index_name = db.get_setting('index_name') or 'Book Index'
    color_scheme = get_color(db)
    return jsonify({
        'index_name': index_name,
        'color_scheme': color_scheme
    })

@app.route('/api/settings/index-name', methods=['POST'])
def set_index_name():
    """Set index name and rename database file to match"""
    db = require_db()
    data = json_body()
    name = text_field(data, 'name')

    if not name:
        return jsonify({'error': 'Name is required'}), 400

    try:
        # Get current database filename
        old_db_name = session.get('active_database')

        # Update the index name in the database first
        db.set_setting('index_name', name)

        # Now rename the database file to match
        if old_db_name:
            success, new_db_name, error = db_manager.rename_database(old_db_name, name)

            if success and new_db_name != old_db_name:
                # Update session to point to new filename
                session['active_database'] = new_db_name
                return jsonify({
                    'success': True,
                    'message': 'Index name saved and file renamed',
                    'new_db_name': new_db_name
                })
            elif not success and error:
                # Name was saved but file rename failed - still a partial success
                return jsonify({
                    'success': True,
                    'message': f'Index name saved (file rename skipped: {error})',
                    'warning': error
                })

        return jsonify({'success': True, 'message': 'Index name saved'})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/settings/color-scheme', methods=['POST'])
def set_color_scheme():
    """Set color scheme"""
    db = require_db()
    data = json_body()
    color = text_field(data, 'color')

    # Validate color format (hex color)
    if not is_hex_color(color):
        return jsonify({'error': 'Invalid color format'}), 400

    try:
        db.set_setting('color_scheme', color)
        return jsonify({'success': True, 'message': 'Color scheme saved'})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/settings/backup', methods=['GET'])
def backup_database():
    """Download the SQLite database file with timestamp"""
    db = require_db()
    index_name = str(db.get_setting('index_name') or 'book_index')
    return send_export(db.export_copy(), index_name, '', 'db', 'application/x-sqlite3')

@app.route('/api/settings/clear', methods=['POST'])
def clear_database():
    """Clear all data (create new index)"""
    db = require_db()
    try:
        db.clear_all_data()
        return jsonify({'success': True, 'message': 'All data cleared. New index created.'})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/custom-properties', methods=['GET'])
def get_custom_properties():
    """Get all custom properties"""
    db = get_current_db()
    if db is None:
        return jsonify({'properties': []})
    properties = db.get_all_custom_properties()
    return jsonify({
        'properties': [{
            'id': prop[0],
            'property_name': prop[1],
            'property_value': prop[2],
            'display_order': prop[3]
        } for prop in properties]
    })

@app.route('/api/custom-properties', methods=['POST'])
def add_custom_property():
    """Add a new custom property"""
    db = require_db()
    data = json_body()
    property_name = text_field(data, 'property_name')
    property_value = text_field(data, 'property_value')

    if not property_name or not property_value:
        return jsonify({'error': 'Property name and value are required'}), 400

    try:
        property_id = db.add_custom_property(property_name, property_value)
        return jsonify({
            'success': True,
            'message': 'Property added',
            'id': property_id
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/custom-properties/<int:property_id>', methods=['PUT'])
def update_custom_property(property_id):
    """Update an existing custom property"""
    db = require_db()
    data = json_body()
    property_name = text_field(data, 'property_name')
    property_value = text_field(data, 'property_value')

    if not property_name or not property_value:
        return jsonify({'error': 'Property name and value are required'}), 400

    try:
        success = db.update_custom_property(property_id, property_name, property_value)
        if success:
            return jsonify({'success': True, 'message': 'Property updated'})
        else:
            return jsonify({'error': 'Property not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/custom-properties/<int:property_id>', methods=['DELETE'])
def delete_custom_property(property_id):
    """Delete a custom property"""
    db = require_db()
    try:
        success = db.delete_custom_property(property_id)
        if success:
            return jsonify({'success': True, 'message': 'Property deleted'})
        else:
            return jsonify({'error': 'Property not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/custom-properties/reorder', methods=['POST'])
def reorder_custom_properties():
    """Reorder custom properties"""
    db = require_db()
    data = json_body()
    property_ids = data.get('property_ids', [])

    if not property_ids:
        return jsonify({'error': 'Property IDs are required'}), 400

    try:
        db.reorder_custom_properties(property_ids)
        return jsonify({'success': True, 'message': 'Properties reordered'})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/books', methods=['GET'])
def get_books():
    """Get all books"""
    db = get_current_db()
    if db is None:
        return jsonify({'books': []})
    books = db.get_all_books()
    return jsonify({
        'books': [{'book_number': num, 'book_name': name, 'page_count': pages}
                  for num, name, pages in books]
    })

@app.route('/api/books/add', methods=['POST'])
def add_book():
    """Add a new book"""
    db = require_db()
    data = json_body()
    book_number = text_field(data, 'book_number')
    book_name = text_field(data, 'book_name')
    page_count = data.get('page_count', 0)

    if not book_number or not book_name:
        return jsonify({'error': 'Book number and name are required'}), 400

    try:
        page_count = int(page_count) if page_count else 0
    except ValueError:
        return jsonify({'error': 'Page count must be a number'}), 400

    try:
        added = db.add_book(book_number, book_name, page_count)
        if added:
            return jsonify({'success': True, 'message': f'Book {book_number} added'})
        else:
            return jsonify({'error': 'Book number already exists'}), 409
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/books/update', methods=['POST'])
def update_book():
    """Update a book"""
    db = require_db()
    data = json_body()
    old_number = text_field(data, 'old_number')
    book_number = text_field(data, 'book_number')
    book_name = text_field(data, 'book_name')
    page_count = data.get('page_count', 0)

    if not old_number or not book_number or not book_name:
        return jsonify({'error': 'All fields are required'}), 400

    try:
        page_count = int(page_count) if page_count else 0
    except ValueError:
        return jsonify({'error': 'Page count must be a number'}), 400

    try:
        updated = db.update_book(old_number, book_number, book_name, page_count)
        if updated:
            return jsonify({'success': True, 'message': f'Book {book_number} updated'})
        else:
            return jsonify({'error': 'Book not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/books/reference-count/<book_number>', methods=['GET'])
def get_book_reference_count(book_number):
    """Get count of references and exclusions for a book"""
    db = require_db()
    try:
        ref_count, exclusion_count = db.get_book_reference_count(book_number)
        return jsonify({
            'book_number': book_number,
            'reference_count': ref_count,
            'exclusion_count': exclusion_count
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/books/delete', methods=['POST'])
def delete_book():
    """Delete a book and all associated references and exclusions"""
    db = require_db()
    data = json_body()
    book_number = text_field(data, 'book_number')

    if not book_number:
        return jsonify({'error': 'Book number is required'}), 400

    try:
        # Delete book custom properties first
        db.delete_book_custom_properties(book_number)
        deleted = db.delete_book(book_number)
        if deleted:
            return jsonify({'success': True, 'message': f'Book {book_number} and all associated data deleted'})
        else:
            return jsonify({'error': 'Book not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 400

# Book Custom Properties endpoints
@app.route('/api/books/<book_number>/properties', methods=['GET'])
def get_book_properties(book_number):
    """Get all custom properties for a book"""
    db = require_db()
    try:
        properties = db.get_book_custom_properties(book_number)
        return jsonify({
            'properties': [
                {
                    'id': p[0],
                    'property_name': p[1],
                    'property_value': p[2],
                    'display_order': p[3]
                }
                for p in properties
            ]
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/books/<book_number>/properties', methods=['POST'])
def add_book_property(book_number):
    """Add a custom property for a book"""
    db = require_db()
    data = json_body()
    property_name = text_field(data, 'property_name')
    property_value = text_field(data, 'property_value')

    if not property_name or not property_value:
        return jsonify({'error': 'Property name and value are required'}), 400

    try:
        property_id = db.add_book_custom_property(int(book_number), property_name, property_value)
        return jsonify({'success': True, 'id': property_id})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/books/properties/<int:property_id>', methods=['PUT'])
def update_book_property(property_id):
    """Update a book custom property"""
    db = require_db()
    data = json_body()
    property_name = text_field(data, 'property_name')
    property_value = text_field(data, 'property_value')

    if not property_name or not property_value:
        return jsonify({'error': 'Property name and value are required'}), 400

    try:
        updated = db.update_book_custom_property(property_id, property_name, property_value)
        if updated:
            return jsonify({'success': True})
        else:
            return jsonify({'error': 'Property not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/books/properties/<int:property_id>', methods=['DELETE'])
def delete_book_property(property_id):
    """Delete a book custom property"""
    db = require_db()
    try:
        deleted = db.delete_book_custom_property(property_id)
        if deleted:
            return jsonify({'success': True})
        else:
            return jsonify({'error': 'Property not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/books/<book_number>/properties/reorder', methods=['POST'])
def reorder_book_properties(book_number):
    """Reorder custom properties for a book"""
    db = require_db()
    data = json_body()
    property_ids = data.get('property_ids', [])

    try:
        db.reorder_book_custom_properties(int(book_number), property_ids)
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/gap-analysis', methods=['GET'])
def gap_analysis():
    """Perform gap analysis on all books"""
    db = require_db()
    try:
        results = db.get_gap_analysis()
        return jsonify({
            'results': [
                {
                    'book_number': num,
                    'book_name': name,
                    'page_count': pages,
                    'gaps': gap_ranges,
                    'gap_count': len(gap_ranges),
                    'excluded': excluded_ranges,
                    'term_count': term_count
                }
                for num, name, pages, gap_ranges, excluded_ranges, term_count in results
            ]
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/gap-exclusions/add', methods=['POST'])
def add_gap_exclusion():
    """Add a gap exclusion"""
    db = require_db()
    data = json_body()
    if not data:
        return jsonify({'error': 'No data provided'}), 400

    book_number = text_field(data, 'book_number')
    page_range = text_field(data, 'page_range')

    if not book_number or not page_range:
        return jsonify({'error': 'Book number and page range are required'}), 400

    try:
        # Parse page range (e.g., "10" or "10-15")
        if '-' in page_range:
            parts = page_range.split('-')
            page_start = int(parts[0])
            page_end = int(parts[1])
        else:
            page_start = int(page_range)
            page_end = page_start

        added = db.add_gap_exclusion(book_number, page_start, page_end)
        if added:
            return jsonify({'success': True, 'message': f'Excluded pages {page_range} from gap analysis'})
        else:
            return jsonify({'error': 'Exclusion already exists'}), 409
    except ValueError as e:
        return jsonify({'error': f'Invalid page range: {str(e)}'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/gap-exclusions/remove', methods=['POST'])
def remove_gap_exclusion():
    """Remove a gap exclusion"""
    db = require_db()
    data = json_body()
    if not data:
        return jsonify({'error': 'No data provided'}), 400

    book_number = text_field(data, 'book_number')
    page_range = text_field(data, 'page_range')

    if not book_number or not page_range:
        return jsonify({'error': 'Book number and page range are required'}), 400

    try:
        # Parse page range
        if '-' in page_range:
            parts = page_range.split('-')
            page_start = int(parts[0])
            page_end = int(parts[1])
        else:
            page_start = int(page_range)
            page_end = page_start

        deleted = db.remove_gap_exclusion(book_number, page_start, page_end)
        if deleted:
            return jsonify({'success': True, 'message': f'Re-included pages {page_range} in gap analysis'})
        else:
            return jsonify({'error': 'Exclusion not found'}), 404
    except ValueError as e:
        return jsonify({'error': f'Invalid page range: {str(e)}'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 400

# AI Term Enrichment endpoints
@app.route('/api/ai/settings', methods=['GET'])
def get_ai_settings():
    """Get AI settings. Reports where each key is stored, never the key itself"""
    db = get_current_db()
    provider = (db.get_setting('ai_provider') or '') if db else ''
    sources = {name: ai_keys.get_source(name) for name in ai_keys.ENV_VARS}

    return jsonify({
        'enabled': bool(db) and db.get_setting('ai_enabled') == 'true',
        'provider': provider,
        'has_key': bool(sources.get(provider)),
        'key_sources': sources
    })

@app.route('/api/ai/settings', methods=['POST'])
def save_ai_settings():
    """Save AI settings"""
    db = require_db()
    data = json_body()
    provider = text_field(data, 'provider')
    api_key = text_field(data, 'api_key')

    if provider and provider not in ai_keys.ENV_VARS:
        return jsonify({'error': f'Unknown provider: {provider}'}), 400
    if api_key and not provider:
        return jsonify({'error': 'Select an AI provider before saving a key'}), 400

    if data.get('clear_key') and provider:
        if not ai_keys.delete_key(provider):
            return jsonify({'error': 'Your system keychain did not allow the key to be removed'}), 500
    elif api_key:
        ai_keys.set_key(provider, api_key)

    db.set_setting('ai_enabled', 'true' if data.get('enabled') else 'false')
    db.set_setting('ai_provider', provider)

    return jsonify({
        'success': True,
        'message': 'AI settings saved',
        'key_sources': {name: ai_keys.get_source(name) for name in ai_keys.ENV_VARS}
    })

@app.route('/api/ai/validate-key', methods=['POST'])
def validate_ai_key():
    """Validate an AI API key by making a minimal API call"""
    data = json_body()
    if not data:
        return jsonify({'error': 'No data provided'}), 400

    provider = data.get('provider')
    api_key = data.get('api_key')

    if not provider:
        return jsonify({'error': 'No provider specified'}), 400
    if not api_key:
        return jsonify({'error': 'No API key provided'}), 400

    try:
        if provider == 'anthropic':
            try:
                import anthropic
            except ImportError:
                return jsonify({'error': 'anthropic package not installed'}), 400

            client = anthropic.Anthropic(api_key=api_key)
            # Make a minimal API call to validate the key
            message = client.messages.create(
                model=ANTHROPIC_MODEL,
                max_tokens=10,
                messages=[{"role": "user", "content": "Hi"}]
            )
            return jsonify({'valid': True, 'message': 'API key is valid'})

        elif provider == 'openai':
            try:
                import openai
            except ImportError:
                return jsonify({'error': 'openai package not installed'}), 400

            client = openai.OpenAI(api_key=api_key)
            # Make a minimal API call to validate the key
            response = client.chat.completions.create(
                model=OPENAI_MODEL,
                max_tokens=10,
                messages=[{"role": "user", "content": "Hi"}]
            )
            return jsonify({'valid': True, 'message': 'API key is valid'})

        else:
            return jsonify({'error': f'Unknown provider: {provider}'}), 400

    except Exception as e:
        error_msg = str(e)
        # Check for common authentication errors
        if 'invalid' in error_msg.lower() or 'auth' in error_msg.lower() or 'key' in error_msg.lower():
            return jsonify({'valid': False, 'message': 'Invalid API key'})
        return jsonify({'valid': False, 'message': f'Validation failed: {error_msg}'})

@app.route('/api/ai/prompts', methods=['GET'])
def get_ai_prompts():
    """Get AI prompts configuration"""
    prompts_path = os.path.join(app.static_folder, 'ai_prompts.json')
    try:
        with open(prompts_path, 'r', encoding='utf-8') as f:
            prompts_data = json.load(f)
        return jsonify(prompts_data)
    except FileNotFoundError:
        return jsonify({'error': 'Prompts file not found'}), 404
    except json.JSONDecodeError as e:
        return jsonify({'error': f'Invalid JSON: {str(e)}'}), 500

@app.route('/api/ai/terms', methods=['GET'])
def get_ai_terms():
    """Get terms for AI enrichment, optionally filtering for terms without notes"""
    db = require_db()
    without_notes = request.args.get('without_notes', 'false').lower() == 'true'

    if without_notes:
        terms = db.get_terms_without_notes()
        return jsonify({
            'terms': [
                {
                    'id': t[0],
                    'term': t[1]
                }
                for t in terms
            ]
        })
    else:
        terms = db.get_all_terms_for_enrichment()
        return jsonify({
            'terms': [
                {
                    'id': t[0],
                    'term': t[1],
                    'description': t[2],
                    'is_tool': t[3]
                }
                for t in terms
            ]
        })

@app.route('/api/ai/enrich', methods=['POST'])
def enrich_terms():
    """Enrich terms using AI API"""
    db = get_current_db()
    if db is None:
        return jsonify({'error': 'No database selected'}), 400

    # Get API settings from database
    provider = db.get_setting('ai_provider')
    api_key = ai_keys.get_key(provider) if provider else None

    if not provider:
        return jsonify({'error': 'No AI provider selected. Please select a provider in AI settings.'}), 400

    if not api_key:
        return jsonify({'error': 'API key not configured. Please save your API key in AI settings.'}), 400

    # Get terms without notes to enrich
    terms = db.get_terms_without_notes()

    if not terms:
        return jsonify({'message': 'No terms without notes to enrich', 'enriched': 0})

    # Load prompt configuration from JSON file
    prompts_path = os.path.join(app.static_folder, 'ai_prompts.json')
    try:
        with open(prompts_path, 'r', encoding='utf-8') as f:
            prompts_config = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return jsonify({'error': 'Could not load AI prompts configuration'}), 500

    if provider not in prompts_config.get('prompts', {}):
        return jsonify({'error': f'No prompt configured for provider: {provider}'}), 400

    provider_config = prompts_config['prompts'][provider]

    # Build prompt with term list
    term_prefix = prompts_config.get('term_prefix', '- ')
    term_separator = prompts_config.get('term_list_separator', '\n')
    term_list = term_separator.join(f"{term_prefix}{t[1]}" for t in terms)

    # Get index name for $course_title
    index_name = db.get_setting('index_name') or 'Untitled Index'

    # Build the full prompt with replacements
    prompt_template = provider_config.get('prompt', '')
    model_name = provider_config.get('model', '')
    prompt = prompt_template.replace('$course_title', index_name).replace('$model', model_name)
    prompt = prompt + '\n' + term_list

    try:
        if provider == 'anthropic':
            try:
                import anthropic
            except ImportError:
                return jsonify({'error': 'anthropic package not installed. Run: pip install anthropic'}), 400

            client = anthropic.Anthropic(api_key=api_key)
            message = client.messages.create(
                model=ANTHROPIC_MODEL,
                max_tokens=16000,  # Shared by the model's thinking and its answer
                messages=[{"role": "user", "content": prompt}]
            )
            # The first block can be thinking rather than text
            response_text = ''.join(b.text for b in message.content if b.type == 'text')

        elif provider == 'openai':
            try:
                import openai
            except ImportError:
                return jsonify({'error': 'openai package not installed. Run: pip install openai'}), 400

            client = openai.OpenAI(api_key=api_key)
            response = client.chat.completions.create(
                model=OPENAI_MODEL,
                max_tokens=4096,
                messages=[{"role": "user", "content": prompt}]
            )
            response_text = response.choices[0].message.content

        else:
            return jsonify({'error': f'Unknown provider: {provider}'}), 400

        # Parse CSV response and update notes
        known_terms = {t[1].lower() for t in terms}
        descriptions = [
            (row[0].strip(), row[1].strip())
            for row in csv.reader(io.StringIO(response_text))
            if len(row) >= 2 and row[0].strip().lower() in known_terms
        ]
        db.update_notes_bulk(descriptions)
        enriched_count = len(descriptions)

        return jsonify({
            'success': True,
            'message': f'Enriched {enriched_count} terms with notes',
            'enriched': enriched_count
        })

    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/ai/import', methods=['POST'])
def import_ai_data():
    """Import AI enrichment data from pasted text"""
    db = require_db()
    data = json_body()
    if not data or 'text' not in data:
        return jsonify({'error': 'No text provided'}), 400

    response_text = data['text']

    # Get all terms for matching
    all_terms = db.get_all_terms_for_enrichment()
    term_map = {t[1].lower(): t[0] for t in all_terms}

    # Parse response
    enriched_count = 0
    blocks = response_text.split('---')
    for block in blocks:
        block = block.strip()
        if not block:
            continue

        term_match = re.search(r'TERM:\s*(.+)', block, re.IGNORECASE)
        desc_match = re.search(r'DESCRIPTION:\s*(.+)', block, re.IGNORECASE)
        tool_match = re.search(r'TOOL:\s*(Yes|No)', block, re.IGNORECASE)

        if term_match and desc_match and tool_match:
            term_name = term_match.group(1).strip()
            description = desc_match.group(1).strip()
            is_tool = tool_match.group(1).lower() == 'yes'

            term_id = term_map.get(term_name.lower())
            if term_id:
                db.update_term_ai_data(term_id, description, is_tool)
                enriched_count += 1

    return jsonify({
        'success': True,
        'message': f'Imported {enriched_count} term descriptions',
        'enriched': enriched_count
    })

@app.route('/api/ai/export', methods=['GET'])
def export_ai_data():
    """Export AI enrichment data as CSV"""
    db = require_db()
    terms = db.get_all_terms_for_enrichment()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Term', 'Description', 'Tool'])
    for _, term, description, is_tool in terms:
        writer.writerow([csv_escape(term), csv_escape(description or ''), {1: 'Yes', 0: 'No'}.get(is_tool, '')])

    return send_file(
        io.BytesIO(output.getvalue().encode('utf-8')),
        as_attachment=True,
        download_name='term_descriptions.csv',
        mimetype='text/csv'
    )

@app.route('/api/ai/copy-prompt', methods=['GET'])
def get_copy_prompt():
    """Get terms formatted as a prompt for manual copy/paste workflow"""
    db = require_db()
    data = request.args
    unenriched_only = data.get('unenriched', 'false').lower() == 'true'

    if unenriched_only:
        terms = db.get_unenriched_terms()
        term_list = '\n'.join(f"- {t[1]}" for t in terms)
    else:
        terms = db.get_all_terms_for_enrichment()
        term_list = '\n'.join(f"- {t[1]}" for t in terms)

    prompt = f"""For each term below, provide:
1. A brief description (1-2 sentences) covering the concept or primary purpose
2. Whether it's a tool (Yes/No)

Terms:
{term_list}

Respond in this exact format for each term:
TERM: [term name]
DESCRIPTION: [brief description]
TOOL: [Yes/No]
---"""

    return jsonify({
        'prompt': prompt,
        'term_count': len(terms)
    })


if __name__ == '__main__':
    ai_keys.migrate_from_databases(db_manager.databases_dir.glob('**/*.db'))

    print("=" * 60)
    print("Book Index Web Interface")
    print("=" * 60)
    print("\nStarting server...")
    print(f"Open your browser to: http://{HOST}:{PORT}")
    print("\nPress Ctrl+C to stop the server")
    print("=" * 60)
    # Never enable debug here: its error page can run arbitrary Python code
    app.run(debug=False, host=HOST, port=PORT)
