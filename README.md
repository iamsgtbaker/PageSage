# Page Sage

A comprehensive offline application for creating and managing book indexes with both command-line and web interfaces. Built for GIAC/SANS certification exam preparation and anyone working with open-book exams.

## Features

### Core Features
- **Offline Operation**: Your index is stored locally in SQLite. Everything works offline except the progress charts and the optional AI features (see [Privacy and Security](#privacy-and-security))
- **Dual Interface**: Command-line tool and modern web interface
- **Smart Reference Handling**: Automatically manages duplicates and groups references by term
- **Multiple Export Formats**: PDF, Excel, CSV, LaTeX, Plain Text, and Markdown
- **CSV Import**: Bulk import references or notes, including files exported from Page Sage
- **Letter-Grouped Display**: Organizes entries alphabetically with letter headings
- **Search Functionality**: Quick search through index terms and notes
- **Simple Reference Format**: Uses `b:p` for single pages and `b:p-p` for page ranges

### Study Tools
- **Study Mode**: Flashcard-based review with terms on front, notes/references on back
- **Keyboard Navigation**: Space to flip, N/P for next/previous cards
- **Notes Support**: Add study notes to any term, displayed in View References

### Book Management
- **Multiple Books**: Track page counts and custom metadata per book
- **Custom Metadata**: Add author, publisher, edition, or any custom properties
- **Drag-to-Reorder**: Organize metadata with intuitive drag and drop

### Organization
- **Multiple Indexes**: Create, switch between, backup, and archive separate indexes
- **Collapsible Sections**: Accordion-style organization in Tools and Settings
- **Customizable Appearance**: Choose from multiple accent colors

### Progress Tracking
- **Visual Progress Charts**: ApexCharts-powered dashboards showing indexing progress
  - Overall progress donut chart
  - Term density by book (terms per 100 pages)
  - Book completion comparison (stacked bar)
  - Gap distribution treemap
- **Summary Statistics**: Total books, pages, indexed pages, and completion percentage
- **Gap Analysis**: Identify unindexed pages with click-to-add functionality
- **Page Exclusions**: Mark front matter, blank pages, or irrelevant sections

### AI Integration (Optional)
- **AI Note Generation**: Automatically generate study notes using Claude or ChatGPT
- **API Key Management**: Keys are stored in your system keychain, never in your index files

## Installation

### Prerequisites

- Python 3.11 or higher
- pip (Python package installer)

### Setup

**New to Python or Terminal?** Follow the step-by-step [Mac installation guide](INSTALL_MAC.md).

1. **Create a virtual environment** (recommended):
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate      # Windows: .venv\Scripts\activate
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Optional:** to generate notes through an AI provider's API, also install its package:
   ```bash
   pip install anthropic          # or: pip install openai
   ```

The SQLite database is created automatically on first use.

## Usage

### Web Interface

The web interface provides a user-friendly way to manage your index:

1. **Start the web server:**
   ```bash
   python web_app.py
   ```
   Or use the launcher: `bash start_web.sh` (Mac/Linux) or `start_web.bat` (Windows).

2. **Open your browser to:**
   ```
   http://127.0.0.1:5757
   ```
   To use another port, set `PAGESAGE_PORT`, for example `PAGESAGE_PORT=8123 python web_app.py`.

3. **Keyboard Shortcuts:**
   | Key | Action |
   |-----|--------|
   | `1-6` | Navigate to tabs (Add Entry, View References, Progress, Books, Tools, Settings) |
   | `0` | Open the index switcher |
   | `/` | Focus search or term input |
   | `Esc` | Close modals or menu |

4. **Study Mode Shortcuts:**
   | Key | Action |
   |-----|--------|
   | `Space` | Flip flashcard |
   | `N` | Next flashcard |
   | `P` | Previous flashcard |
   | `Esc` | End study session |

### Command-Line Interface

The CLI tool provides quick access to all indexing functions:

#### Add an Entry

```bash
# Add a single page reference
python index_cli.py add "machine learning" 1:42

# Add a page range reference
python index_cli.py add "neural networks" 2:15-18
```

#### List All Entries

```bash
python index_cli.py list
```

Output example:
```
A
----------------------------------------
  artificial intelligence: 1:10, 1:25-28, 2:5

B
----------------------------------------
  backpropagation: 2:45-47
  Bayesian inference: 3:12, 3:20

Total: 3 entries
```

#### Search for Entries

```bash
python index_cli.py search "learning"
```

#### Delete an Entry

```bash
# Delete a specific reference
python index_cli.py delete "old term" 1:10

# Delete all references for a term
python index_cli.py delete "old term"
```

#### Update a Reference

```bash
python index_cli.py update "machine learning" 1:42 1:45
```

#### Export the Index

```bash
# Export to LaTeX format (default)
python index_cli.py export -f latex -o index.tex

# Export to PDF
python index_cli.py export -f pdf -o index.pdf

# Export to plain text
python index_cli.py export -f plain -o index.txt

# Export to Markdown
python index_cli.py export -f markdown -o index.md

# Set the title shown on the export
python index_cli.py export -f pdf -o index.pdf -t "Study Guide"
```

Excel and CSV exports are available in the web interface only.

#### Using a Different Database

```bash
# All commands support the -d flag to specify a database file
python index_cli.py -d myproject.db add "term" 1:5
python index_cli.py -d myproject.db list
```

#### Help

```bash
# Get general help
python index_cli.py -h

# Get help for a specific command
python index_cli.py add -h
```

## Reference Format

The application uses a simple format for book and page references:

- **Single page**: `b:p` (e.g., `1:42` = book 1, page 42)
- **Page range**: `b:p-p` (e.g., `2:15-18` = book 2, pages 15-18)

Where:
- `b` = book number (integer)
- `p` = page number (integer)

Book and page numbers can be at most 1,000,000.

## Export Formats

### LaTeX Format

Produces output styled for LaTeX documents with proper escaping of special characters.

### PDF Format

Direct PDF generation with professional formatting, ready to print.

### Plain Text Format

Clean, readable plain text with letter headings and timestamps.

### Markdown Format

GitHub-flavored Markdown for documentation or web publishing.

### Excel Format

An `.xlsx` workbook with a cover sheet and an index sheet. All cells are stored as text, so terms such as `=SUM()` are never run as formulas.

### CSV Format

Two columns, for spreadsheets or for importing back into Page Sage. Text beginning with `=`, `+`, `-` or `@` gets a leading apostrophe (`'`) so that spreadsheet programs do not run it as a formula. Page Sage removes the apostrophe on import.

## Importing CSV

Use **Tools → Import from CSV**. A header row such as `Term,References` or `Term,Notes` is skipped.

| Import | Format | Example |
|--------|--------|---------|
| References | `term,reference1,reference2,...` | `neural networks,2:15-18,3:10` |
| Notes | `term,note` | `TCP,"Reliable, connection-oriented protocol"` |

References you already have are skipped. Importing a note for an existing term replaces its current note.

## Privacy and Security

Page Sage is a single-user app with no login. It accepts connections only from your own computer, and refuses requests made by other websites open in your browser.

### What uses the internet
- **Progress charts** load the ApexCharts library from cdn.jsdelivr.net. The version is fixed and verified by checksum.
- **The page font** loads from Google Fonts. Without a connection a system font is used.
- **AI features**, only if you use them, send your index name and the terms that have no notes to the provider you choose.

Nothing else leaves your computer.

### AI API keys

| System | Where the key is stored |
|--------|-------------------------|
| macOS | Keychain |
| Windows | Credential Manager |
| Linux | Secret Service (GNOME Keyring, KWallet) |
| No keychain available (servers, containers) | In memory until Page Sage closes |

- One key per provider is shared by all your indexes.
- Instead of saving a key you can set `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` before starting Page Sage. A saved key takes priority.
- Older versions kept the key in the index file. It is moved to your keychain the next time the web app starts. Backups made with those versions may still contain a key, so treat them as private or replace the key.
- Backups and imported indexes never include a key.
- macOS may ask you to allow access to the keychain, for example after a Python upgrade.

Index files themselves are not encrypted.

## Database Structure

The application uses SQLite with the following main tables:

### Terms Table
- `id`: Primary key
- `term`: Index term (unique, case-insensitive)
- `notes`: Study notes for the term
- `created_at`: Timestamp

### References Table
- `id`: Primary key
- `term_id`: Foreign key to terms
- `book_number`: Book number
- `page_start`: Starting page
- `page_end`: Ending page (NULL for single pages)
- `created_at`: Timestamp

### Books Table
- `book_number`: Primary key
- `book_name`: Name/title of the book
- `page_count`: Total pages (for gap analysis)
- `created_at`: Timestamp

## File Structure

```
PageSage/
├── database.py          # Database operations
├── formatter.py         # Export formatting
├── ai_keys.py           # AI key storage (system keychain)
├── index_cli.py         # Command-line interface
├── web_app.py           # Flask web application
├── requirements.txt     # Python dependencies
├── README.md            # This file
├── QUICKSTART.md        # Quick reference guide
├── MARKETING.md         # Feature overview
├── templates/
│   └── index.html       # Web interface template
├── static/
│   ├── style.css        # Styling
│   ├── script.js        # JavaScript functionality
│   ├── logo-icon.jpg    # Application logo
│   └── favicon.ico      # Browser favicon
├── demo/
│   └── demo_index.db    # Demo database
└── databases/           # User databases (git-ignored)
```

## Tips and Best Practices

1. **Set Page Counts**: Add page counts to books to enable progress tracking and gap analysis.

2. **Use Notes**: Add study notes to terms for flashcard-based review in Study Mode.

3. **Track Progress**: Check the View Progress tab regularly to identify under-indexed books.

4. **Regular Backups**: Use Settings → Index Management → Backup to save your work.

5. **Multiple Databases**: Use separate database files for different courses or exams.

6. **Keyboard Shortcuts**: Use number keys 1-6 to quickly switch between tabs.

## Troubleshooting

### "Invalid reference format" error
- Make sure you're using the correct format: `b:p` or `b:p-p`
- Use only numbers for book and page values
- Don't include spaces

### Web interface won't start
- Check that Flask is installed: `pip install -r requirements.txt`
- Make sure port 5757 is not already in use
- Try a different port: `PAGESAGE_PORT=8123 python web_app.py`
- On a Mac, avoid port 5000. AirPlay Receiver uses it

### Database locked error
- Close the web interface before using the CLI on the same database
- Or use a different database file with the `-d` flag

### "No system keychain is available" in AI settings
- Check that keyring is installed: `pip install -r requirements.txt`
- On Linux, install and unlock a Secret Service provider such as GNOME Keyring
- Or set `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` before starting Page Sage

### Progress charts not showing
- Check your internet connection. The chart library is loaded online
- Ensure page counts are set for books in the Books tab
- Check browser console for JavaScript errors

## Third-Party Libraries

This project uses the following open-source libraries:

- **[Flask](https://flask.palletsprojects.com/)** - BSD 3-Clause License
- **[ReportLab](https://www.reportlab.com/)** - BSD License
- **[openpyxl](https://openpyxl.readthedocs.io/)** - MIT License
- **[keyring](https://github.com/jaraco/keyring)** - MIT License
- **[ApexCharts](https://apexcharts.com/)** - ApexCharts Community License (free for individuals, non-profits, educators, and organizations with < $2M annual revenue). See [ApexCharts License](https://apexcharts.com/license/).

## License

This project is released under the **Creative Commons Attribution-NonCommercial 4.0 International License (CC BY-NC 4.0)**.

You are free to:
- **Share** — copy and redistribute the material in any medium or format
- **Adapt** — remix, transform, and build upon the material

Under the following terms:
- **Attribution** — You must give appropriate credit, provide a link to the license, and indicate if changes were made.
- **NonCommercial** — You may not use the material for commercial purposes.

See the [LICENSE](LICENSE) file for the full license text, or visit [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/).

**Note**: ApexCharts (used for progress visualization) has its own license terms. See [ApexCharts License](https://apexcharts.com/license/) for details.

## Contributing

Suggestions and improvements welcome! This is a standalone offline tool designed for exam preparation and study.

## Created For

SANS/GIAC students, certification candidates, and anyone facing open-book exams with massive reference materials.
