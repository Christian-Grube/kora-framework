# Skill Permission Profile

Version 0.4, draft. Text and schema are under the licence of this repository (Apache 2.0). Comments: open an issue.

Changes: 0.3 adds approval rules to rule 4 (drafts the operator lets through without a person). 0.2 added `delegate` and rule 9 (handing work to other workers).

## What it is

An agent that can call tools can do whatever those tools allow. A prompt that says "never send mail without asking" is a wish, not a limit: text the agent reads can talk it out of the wish.

A **permission profile** is a short declaration next to a skill. It says which commands of which systems the skill may call, and how far a call may go. The platform enforces it outside the model. A model that has been talked into anything can still only do what the profile allows.

The profile fits into the front matter of a `SKILL.md` file (the Agent Skills format) and needs nothing else from that format. It works with any way of reaching a system, including MCP servers.

## The declaration

```yaml
---
name: customer-mail
description: Read unanswered customer mails and draft replies.
permission: draft
gateways:
  mailbox: [inbox.unanswered, reply.draft]
  warehouse: [stock.get]
---
```

| Key | Meaning |
|---|---|
| `permission` | The highest level a call of this skill may have: `read`, `draft` or `act`. Each level includes the ones before it. Default: `read`. |
| `gateways` | The systems this skill may reach, each with the list of commands it may call. A command that is not listed does not exist for the skill. |
| `delegate` | Optional. The skills whose workers this skill's worker may hand parts of its task to. A skill that is not listed cannot be reached this way. |
| `owner` | Recommended. The person or team who answers for the skill. Rights that nobody answers for stay granted after the need is gone; a platform should name skills without owner, and skills that did not run for a long time, so someone pauses or removes them. |

A JSON Schema for these keys is in [skill-permission-profile.schema.json](skill-permission-profile.schema.json).

## The three levels

The level of a command is a property of the command. The side that connects the system declares it, once. The skill does not choose it.

| Level | A call at this level | Example |
|---|---|---|
| `read` | returns data and changes nothing | look up stock |
| `draft` | prepares an action and stops. A person reads the draft and decides. Only then is the action carried out. | a reply to a customer, a purchase order |
| `act` | changes something at once, without a person | write a note to a customer record |

A command without a declared level is not offered to any skill. There is no default that could let a write run alone.

## What a platform must do

A platform conforms to this profile if all of the following hold. "The worker" is the model run that executes a skill.

1. **Enforced outside the model.** Every call of the worker passes a component that the worker cannot change or bypass. The rules below are applied there, not in a prompt.
2. **Unlisted means refused.** A call to a command that the skill's `gateways` does not list is refused and reaches no system.
3. **Level above the profile means refused.** A call to a command whose level is higher than the skill's `permission` is refused, even if the command is listed.
4. **A draft is not an action.** A `draft` call creates a draft and carries out nothing. The action runs once, after a person with the right to decide has approved it. By default that person is not the one who asked. The one exception is an **approval rule** of the operator: a rule may approve drafts of one command whose content meets fixed conditions. The platform checks the conditions against the draft as the system side built it, outside the model; the worker cannot set or see the rule. A rule never approves a draft from a job that read manipulated content or a draft that carries a warning, it approves at most a fixed number a day, and its decisions are recorded like a person's, naming the rule. A rule is configuration of the operator, not part of a skill: a skill cannot bring its own.
5. **The person travels with the call.** Each call carries who the work is for and that person's data scope (for example a region). The scope comes from the person's roles, never from the worker, and the system side filters by it. A skill cannot widen it.
6. **Using a skill is a right.** A person can start a skill only if one of their roles names it. A request outside the roles is refused before a worker starts.
7. **A wider profile needs a second person.** A change to `permission` or `gateways` takes effect only after someone other than its author has released it. A platform may let a single maintainer switch this off; it must then say so.
8. **Every decision leaves a trace.** Each call, refusal, draft and decision is recorded with time, person, skill, command and level. The record needs no content.
9. **Handing work on stays inside the profile.** Where a worker can hand parts of its task to other workers, it reaches only the skills its `delegate` lists, none with a wider `permission` than its own, and each one only if the person's roles include it (rule 6). The other worker works for the same person with the same data scope. A worker that was handed work cannot hand it on. A mark that the worker read manipulated content goes down to the workers it hands work to, and a mark they get comes back up.

Rules 1 to 6 are the core. A platform that keeps them can state "conforms to Skill Permission Profile 0.2 (core)"; with 7 and 8, "(full)". Rule 9 applies to platforms on which workers hand work to other workers; a platform without that feature meets it trivially.

## Approval at scale

Where many similar drafts come in, people stop reading and approve whatever comes. A platform that conforms should give people fewer drafts to decide, not faster buttons:

- **Rules for the plain cases** (rule 4), so that people see the drafts that need judgement.
- **Deciding similar drafts together only after a sample**: a person must have opened some of them before approving all; drafts with a warning are always decided on their own.
- **Numbers that show approvals without reading**: how often drafts are approved within seconds of being opened, and which skills' drafts are rejected. Numbers about one person are numbers about how someone works; collect them only where the organisation has decided so.

## With MCP

An MCP server offers tools. It can add annotations such as `readOnlyHint` or `destructiveHint`. These are hints from the server. The profile is a decision of the operator:

- The operator lists the tools of a server that exist for the platform, each with a level. A tool that is not listed does not exist.
- `readOnlyHint: true` is a reason to propose `read`. It is not a reason to skip the decision.
- A tool that sends, orders, pays or deletes gets `draft` unless the operator has decided that it may run alone.

## What the profile does not do

- It does not make a model resist manipulation. It limits what a manipulated model can cause.
- It does not check that a draft is good. A person does.
- It does not protect data that a `read` command returns to a skill that may call it. Choose the commands of a skill with that in mind.

## Checking a platform

Where a system sees only the platform's technical user, rule 5 rests on configuration: each call must carry the person's scope into the system's filter. A platform should show for every command whether it filters by each scope key of the roles that reach it, and run tests that call a read command as a person with a scope and check that nothing outside it comes back. KORA does both (`kora check`, `kora eval scope`).

The [Agent Attack Suite](agent-attack-suite.md) turns the rules into attacks with a pass criterion each. KORA is the reference implementation and runs the suite with `kora eval attacks`.
