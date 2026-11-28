#!/bin/sh
# Runs claude with --include-hook-events so the stream shows every hook that fired and what it
# answered. Use it as the agent command of the wrapper (the wrapper copies this file into the
# container and runs it from there):
#   FACTORY_AGENT_CMD=factory/agent-with-hook-events.sh factory/run-agent.sh TICKET --stream
exec claude "$@" --include-hook-events
