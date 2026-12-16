#!/bin/bash
set -e

if [ "${RUN_FUND_SIZE_CRON:-false}" = "true" ]; then
	echo "Starting iShares fund-size cron import..."
	exec python -u -m app.load_script
fi

echo "🚀 Starting ETF Analytics API Backend..."

# Initialize database
echo "📊 Initializing database..."
python -c "from app.db.database import init_db; init_db()" || echo "⚠ init_db failed, continuing..."
echo "✓ Database initialized"

# Start the application
echo "🎯 Starting Uvicorn server..."
exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
