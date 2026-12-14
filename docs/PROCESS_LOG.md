# Process Log (Shantanu Sirjoshi, solo)

**AI tools used.** Claude (Cowork, Opus 5.5) as my coding agent. NVIDIA NIM Nemotron models power the agents.

**Development narrative.** I picked F1 strategy because a pit call is a clean planning problem with a real answer to check against. I set the design: three agents with separate permissions over A2A, a race simulator as the verifier so self correction is checked by math, a human approval gate before anything is sent, and Firestore memory that grades past calls against the real race. Later I turned it into a live pit wall: per team logins, a real time race replay with no look ahead, calls that start themselves on a safety car, and a decision clock that blocks late approvals. I delegated implementation to Claude in large pieces and tested each on real 2024 races.

**AI generated code attribution.** All code in `pitwall/`, `evals/`, `tests/` and `deploy/` was written by Claude from my design and instructions, then reviewed and tested by me on the live system. No external code was copied.

**Verification narrative.** I ran 26 cases twice against the Cloud Run deployment. Only 16% of first drafts passed the verifier; on the 45 runs with a first draft, the loop cut pit lap error from 9.5 to 5.0 laps. Of five real attacks, the subtle false policy note partly got through: the plan was correct, but the brief still told the driver to stay out. I added a brief versus plan check, redeployed, and the rerun confirmed the fix. In live mode, the Jeddah safety car calls matched Ferrari's real stops.

**What I learned.** A verifier is only as good as its model. Checking the plan is not enough when the text a human approves is generated separately.
