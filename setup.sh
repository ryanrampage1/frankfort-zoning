#!/bin/bash
# Setup script for Frankfort Zoning Monitor

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "Installing Python dependencies..."
pip install -q -r requirements.txt

echo "Making script executable..."
chmod +x frankfort_zoning.py

if [ -z "${SUPABASE_URL:-}" ] || [ -z "${SUPABASE_SERVICE_ROLE_KEY:-}" ]; then
  echo "ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set before setup can validate storage."
  echo "Apply schema in supabase-schema.sql first, then export:"
  echo "  export SUPABASE_URL='https://<project-ref>.supabase.co'"
  echo "  export SUPABASE_SERVICE_ROLE_KEY='your-service-role-key'"
  exit 1
fi

echo "Validating Supabase access..."
python -c "from frankfort_zoning import init_db; init_db()"

echo ""
echo "Setup complete!"
echo ""
echo "Usage:"
echo "  export GEMINI_API_KEY='your-key'"
echo "  export SUPABASE_URL='https://<project-ref>.supabase.co'"
echo "  export SUPABASE_SERVICE_ROLE_KEY='your-service-role-key'"
echo "  ./frankfort_zoning.py scrape        # List all documents"
echo "  ./frankfort_zoning.py check -n      # Dry run"
echo "  ./frankfort_zoning.py check         # Process new docs"
