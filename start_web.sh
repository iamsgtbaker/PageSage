#!/bin/bash
# Book Index Manager - Web Interface Launcher

echo "================================================"
echo "  Book Index Manager - Web Interface"
echo "================================================"
echo ""
echo "Starting web server..."
echo ""
echo "Once started, open your browser to:"
echo "  http://127.0.0.1:5757"
echo ""
echo "Press Ctrl+C to stop the server"
echo "================================================"
echo ""

cd "$(dirname "$0")" || exit 1

# Prefer the project's virtual environment when there is one
if [ -x .venv/bin/python ]; then
    exec .venv/bin/python web_app.py
fi
exec python3 web_app.py
