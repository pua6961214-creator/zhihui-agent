#!/bin/bash
set -eu
cd "$(dirname "$0")"
sh scripts/start-docker.sh
open "http://$(docker compose port studio 8126)/"
