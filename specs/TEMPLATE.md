# Spec: short name of the change

## Problem and users

- Users: <who has the problem>
- Today: <what happens now>
- Why it matters: <what it costs them>

## Business rules

1. <A rule the system must always obey.>
2. <Another rule. One rule per line, each one testable.>

## Non-goals

- <Something a reader might expect but this change must not do.>

## Failure cases

| Situation | Expected result |
|---|---|
| <What can go wrong> | <What the system does, exactly> |

## Constraints

- Files that may change: <paths>
- Must not be edited: <paths, such as existing tests>
- <Limits on the design, runtime, dependencies>

## Acceptance criteria

Each criterion names how it is checked.

**Given-When-Then examples**

1. Given <starting state>, when <action>, then <observable result>. Check: <test or command>.
2. Given <starting state>, when <action>, then <observable result>. Check: <test or command>.
3. Given <starting state>, when <action>, then <observable result>. Check: <test or command>.

**EARS statements**

- When <trigger>, the system shall <response>.
- If <unwanted condition>, then the system shall <response>.
