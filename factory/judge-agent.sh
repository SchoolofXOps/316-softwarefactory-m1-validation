#!/usr/bin/env bash
# judge-agent.sh: the command factory/run-agent.sh runs INSIDE the container when the agent is a judge.
#
# run-agent.sh writes "Implement the ticket below ... " and a blank line before the file it is given.
# A judge is not asked to implement anything, so those two lines are dropped, and the rest goes to
# the agent with every tool switched off: one question, one answer.
tail -n +3 | exec claude "$@" --tools ""
