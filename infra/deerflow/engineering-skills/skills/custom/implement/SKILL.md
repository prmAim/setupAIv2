---
name: implement
description: "Implement a piece of work based on a spec or set of tickets."
---

Implement the work described by the user in the spec or tickets.

If the user passes a ticket reference, fetch it from the issue tracker and state its title before starting. If the reference is ambiguous, ask.

Call the Skill tool with "tdd" where possible, at pre-agreed seams.

Run typechecking regularly, single test files regularly, and the full test suite once at the end.

Once done, call the Skill tool with "code-review" to review the work.

Commit your work to the current branch.

## DeerFlow execution contract

This is a pinned engineering process. The trusted controller explicitly activates skills and their dependencies. Requests for the Skill tool or slash commands mean activation through that controller; they do not grant a shell or new tool permissions. Use only tools provided for this role. For a missing tool or a new human decision, preserve a blocked result. Previously approved criteria and test seams remain applicable; never invent approval. Resource links are relative to this skill directory.
