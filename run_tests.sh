#!/usr/bin/env sh
set -eu

if [ -z "${JWT_SECRET:-}" ]; then
  export JWT_SECRET="test-only-secret"
fi

echo "[1/3] Running unit tests..."
pytest -q unit_tests

echo "[2/3] Running API tests..."
pytest -q API_tests

echo "[3/3] Summary"
echo "All unit_tests and API_tests passed."
