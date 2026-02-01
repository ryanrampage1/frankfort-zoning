#!/bin/bash
# Setup script for Frankfort Zoning Monitor

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "Installing Python dependencies..."
pip install -q -r requirements.txt

echo "Making script executable..."
chmod +x frankfort_zoning.py

echo "Initializing database..."
python -c "from frankfort_zoning import init_db; init_db()"

echo ""
echo "Setup complete!"
echo ""
echo "Usage:"
echo "  export GEMINI_API_KEY='your-key'"
echo "  ./frankfort_zoning.py scrape        # List all documents"
echo "  ./frankfort_zoning.py check -n      # Dry run"
echo "  ./frankfort_zoning.py check         # Process new docs"
