[繁體中文](README.zh-TW.md)

# TopsailAI Weixin Failover

Keep your WeChat assistant answering messages even when the computer it runs on
stops working.

## Who it is for

| You are | You want | This gives you |
|---|---|---|
| Someone who runs a WeChat assistant on one computer | Messages answered even when that computer goes down | A second computer that takes over on its own |
| Someone who has been woken up by a dead bot | To stop being the person who restarts things | The handover happens without you |
| Someone who tried running the bot on two computers | One bot, not two answering at once | Only one computer answers at any moment |

## The problem

A WeChat assistant runs on one computer. That is fine until the computer stops:
a power cut, a crash, a network cable pulled out. From that moment the bot is
silent, and the only fix is a person noticing and starting it somewhere else.

The obvious answer is to run the same bot on two computers. That is worse. One
WeChat account has one place to read new messages from, so two computers reading
at the same time lose messages, answer twice, or both go quiet. You end up with a
new problem instead of a fix.

## What this does

Two computers share one job. One of them answers WeChat. The other one watches
and waits, and steps in only when the first one stops proving it is still there.

- **Only one answers at a time.** The waiting computer takes over only after the
  working one has been silent long enough to be sure it is gone.
- **Coming back is automatic too.** When the first computer returns, the second
  one hands the bot back and goes back to waiting. Nobody has to decide.
- **A broken second computer never stops the first.** If the waiting computer is
  unreachable, the working one keeps answering. Losing the backup must not cost
  you the service you already had.
- **It tells you what happened.** Which computer is answering, when the last sign
  of life arrived, and why the current state is what it is.

## Three ways people use it

**The computer that answers goes down at night.** You are asleep. The second
computer notices that the first has gone quiet, starts answering WeChat, and your
messages keep getting replies. In the morning you see what happened and when.

**The computer comes back.** You start it again. It does not grab the bot back
while the second computer is still answering; the second computer finishes what
it is doing, hands the bot over, and goes back to waiting. No message is answered
twice.

**The backup computer is the one that breaks.** You lose the second computer
entirely. The first one keeps answering WeChat exactly as before, and tells you
that it is running without a backup. Nothing you rely on stops.

## The journey

```mermaid
flowchart LR
    A["Your assistant answers WeChat on one computer"] --> B["A second computer waits and watches"]
    B --> C{"The first computer goes quiet?"}
    C -->|"No"| B
    C -->|"Yes"| D["The second computer starts answering"]
    D --> E["Your messages still get replies"]
    E --> F["The first computer comes back"]
    F --> G["The second computer hands the bot back"]
    G --> B
```

## What makes it different

- **It is built for the case where the backup is the thing that fails.** Most
  setups treat a missing backup as a reason to stop. Here it is a reason to keep
  serving, because the computer that is already answering is the one you care
  about.
- **It does not trust the other computer's word.** A computer that claims to be
  answering may be wrong. Before giving up the bot, a computer checks whether it
  can still reach WeChat itself, and keeps working if it can.
- **There is nothing to operate.** No dashboard to watch, no button to press when
  a computer returns. The handover and the hand-back both happen on their own.
- **It only does one thing.** It decides which computer answers WeChat. It does
  not touch your assistant's conversations or its memory.

## Status

Available. The behaviour described above is implemented and covered by tests,
including the cases where the backup is unreachable, where both computers briefly
disagree, and where a computer comes back mid-conversation.

## License

MIT. See LICENSE. Questions and reports are welcome through the repository's
issue tracker.

Developers: see docs/DEVELOPMENT.md.
