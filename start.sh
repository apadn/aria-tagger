#!/usr/bin/env bash
cd "$(dirname "$0")"
python -m pip install -q -r requirements.txt
[ -d data/demo ] || python seed.py
python server.py
