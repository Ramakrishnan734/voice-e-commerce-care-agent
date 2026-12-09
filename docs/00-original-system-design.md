# Voice E-commerce Customer Care Agent — System Design

## Overview
A voice-based customer care agent (Flipkart/Amazon-style support) with no menu tree
and no hold time. User speaks, the system transcribes, routes to the right agent,
performs the action, and speaks the response back.

Being rebuilt from scratch in Google Antigravity (Google AI Pro subscription).

## Goals
- Build ASAP and learn the stack by building it, not learn-then-build
- Flagship differentiator project for June 2027 campus placements
- Finish before Pongal 2027

## Stack
- STT: Whisper
- Orchestration: LangGraph + Groq
- API: FastAPI
- TTS: ElevenLabs
- Database: PostgreSQL (mock order data)
- Session store: Redis
- Containerization: Docker
- Deployment: AWS EC2
- Frontend: React (mic button only)

## Architecture

```
User (mic) → React frontend
           → FastAPI backend
               → Whisper STT
               → Orchestrator (LangGraph + Groq)
                   - owns Redis session state (single writer)
                   - pure LLM-based intent routing
                   → Sub-agent (stateless: input + context in, output out)
                       - Auth      : verify by registered mobile number (no OTP)
                       - Order     : track / cancel / return
                       - Complaint : damaged / wrong item → raises ticket
                       - Refund    : status, escalation
                   ← reads/writes PostgreSQL (mock orders)
               → ElevenLabs TTS
           ← audio response → React frontend
```

## Core Design Decisions
- **Session ownership**: Orchestrator is the single writer to Redis session state.
  Sub-agents are stateless — they take input + context and return output.
- **Session lifetime**: one call = one session. Session dies when the call ends.
  No resuming a session across calls.
- **Routing**: pure LLM-based intent classification via Groq — not hybrid
  keyword+LLM routing.
- **Audio pipeline**: request-response, not streaming. Full audio clip is sent
  once via REST, not over WebSocket / chunked streaming.
- **Repo structure**: monorepo — all agents are modules inside one FastAPI app,
  not separate services. No independent scaling/deploy needed for this project.
- **Build order**: vertical slice first. Build the full pipeline (STT →
  Orchestrator → one sub-agent → Postgres → TTS) for a single agent (Order)
  before replicating the pattern to Auth, Complaint, and Refund.

## Build Process Decisions
- **Tooling split** (Antigravity vs. hand-written):
  - Scaffolding, Docker, Postgres setup, boilerplate → full Antigravity generation,
    no line-by-line review needed.
  - Orchestrator routing logic + Redis session contract → Antigravity drafts a
    first implementation from spec, reviewed and corrected by hand. This is
    where the actual learning happens, given prior IBM Coursera coursework
    (Fundamentals of Building AI Agents; Agentic AI with LangChain and
    LangGraph; Agentic AI with LangGraph, CrewAI, AutoGen and BeeAI) and prior
    hands-on LangGraph + Groq work.
  - First sub-agent (Order) → same draft-then-correct pattern. This becomes the
    template the other three agents are copied from, so care here matters most.
  - Remaining 3 sub-agents (Auth, Complaint, Refund) → Antigravity pattern-matches
    from the corrected Order agent, lighter review.
- **Self-check after each agent**: be able to explain the agent's logic back,
  unaided, in under 2 minutes. If not, put more manual work into that agent
  before moving on.

## Open Gaps (not yet resolved)
These are implementation-level decisions still needed before/while building:

1. **Multi-turn handling within one session** — does the Orchestrator treat
   every utterance as a fresh intent classification, or track conversation
   context (e.g. "it" referring to the order just discussed)? Affects what
   gets stored in Redis beyond session existence (turn history, last-mentioned
   order ID, etc.).
2. **Auth strength tradeoff** — verifying by spoken mobile number with no OTP is
   weak by design. Decide whether to call this out proactively in interviews as
   a known, intentional scope limitation.
3. **Intent-not-recognized / low-confidence fallback** — no defined behavior
   when Groq's routing doesn't confidently match any of the 4 intents.
4. **STT failure / unclear audio** — no defined behavior for empty or garbled
   Whisper transcription (background noise, silence, unclear speech).
5. **Agent-to-agent handoff contract** — the exact shape of "input + context in,
   output out" is not yet fixed: what fields context contains (transcribed
   text, order ID, auth status, etc.) and what every sub-agent must return
   (plain text vs. structured data for the Orchestrator to format).
6. **Ticket/reference ID generation** (Complaint agent) — format not decided
   (UUID, sequential, Postgres auto-increment), and whether it needs to be
   read back to the user as speech (spoken alphanumeric IDs are poor voice UX).
7. **Latency budget** — no target end-to-end latency set. STT + LLM routing +
   sub-agent + TTS all add up serially given the non-streaming pipeline.
8. **Secrets/config management** — no stated approach for Groq/ElevenLabs API
   keys, Postgres credentials, AWS credentials (.env + .gitignore vs. AWS
   Secrets Manager vs. Docker secrets).
9. **Observability/logging** — nothing defined for logging intent-classification
   decisions, session lifecycle, or errors. Useful for demos and interviews
   ("here's how the orchestrator routed this call").

Priority to resolve before writing code: **1, 3, 5** — these change the actual
interfaces between components. The rest (2, 4, 6, 7, 8, 9) can be decided
quickly but shouldn't be silently skipped.
