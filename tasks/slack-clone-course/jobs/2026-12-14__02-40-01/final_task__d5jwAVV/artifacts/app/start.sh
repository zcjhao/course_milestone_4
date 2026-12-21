#!/bin/sh
mkdir -p /app/data
exec python3 /app/supervisor.py
