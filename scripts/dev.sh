#!/bin/bash
# Start the full development environment
#
# Note: The Python backend is spawned and managed by Electron, not this script.
# This ensures Electron can capture all backend stdout/stderr for the log panel.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

echo "Starting Stingray Explorer development environment..."

# Start the Electron app (it will spawn and manage the Python backend)
echo "Starting Electron app..."
echo "Note: Python backend will be started by Electron for proper log capture."
cd "$PROJECT_ROOT" || exit 1

# Electron owns the backend process tree and the backend watches its parent.
# Do not terminate processes discovered by matching command lines on exit.
# Use dev:linux on Linux to disable sandbox (avoids permission issues)
if [[ "$OSTYPE" == "linux-gnu"* ]]; then
    exec npm run dev:linux
else
    exec npm run dev
fi
