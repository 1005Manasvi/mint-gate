# Mint-Gate: resume bullets

Pick 3–5 for a resume; the numbers are reproducible from the repository (README "Results", `docs/models.md`).

**Mint-Gate: AI forensics gate for NFT minting** (Python, PyTorch, Solidity, Postgres/pgvector, Docker, Azure) ·
github.com/1005Manasvi/mint-gate

- Built an end-to-end system that verifies artwork **before** it can be minted: an off-chain AI pipeline (AI-image
  detection, manipulation forensics, copy detection, C2PA provenance) signs EIP-712 verdicts, and Solidity contracts
  refuse to mint without a valid one; deployed and source-verified on Ethereum Sepolia and Base Sepolia.
- Shipped an AI-image detector chosen by an **out-of-source benchmark gate**, linear probes on frozen
  CLIP-B/32 + SigLIP 2 (OOS AUC 0.925 vs 0.894 for v1, +4.6 pp balanced accuracy with a bootstrap CI). It flags
  85.7 % of real AI-generated NFT collections it never trained on.
- Designed a copy-detection engine (PDQ + SSCD/DINOv2 fusion + region crops) over a **285k-image pgvector index of
  48 Ethereum NFT collections**: painting copies micro-AP 0.82 → 0.905, search p95 15 ms; exact re-uploads of
  indexed NFTs blocked 98 %. Measured on 900 real copymint tokens (RR/BAYC, PHAYC).
- Wrote contracts v2 (registry with EIP-712 verdicts, disputes with bonds and pull payments, revocation,
  ERC-2981) with **100 % test coverage**, Foundry fuzz + invariant suites and Slither 0 high/medium. Handed admin,
  pauser and treasury to a **2-of-3 Safe** with a 1-hour timelock on policy changes, executed on both testnets.
- Engineered the production stack: stateless Flask API + RQ workers + reorg-safe chain indexer, Sign-In with
  Ethereum with CSRF-protected sessions, strict CSP, append-only audit log, and Docker images built, smoke-tested and
  **Trivy-scanned in CI** (GHCR).
- Containerised the stack (API image without ML deps, model worker with SHA-256-pinned weights; GHCR, Trivy) and
  ran it publicly at **$0** behind a Cloudflare tunnel; wrote Azure infrastructure as code (Bicep: Container Apps
  with scale-to-zero and a KEDA-scaled worker, Key Vault + managed identity); structured JSON logs and alerting on
  error rate, queue age, indexer lag and wallet balance; load-tested the async analysis flow with Locust.

Short version (one line): *Built and deployed an AI + blockchain system that blocks forged / AI-generated art
from being minted as NFTs: benchmark-gated detectors, a 285k-NFT vector index, audited Solidity contracts under
Safe governance, and a monitored, containerised deployment.*

Interview talking points:
- Why the chain stores verdicts but not detection: on-chain ML is not feasible, so the trust boundary is the
  verifier key plus public, re-checkable report hashes and a timelocked policy.
- Benchmark-first model selection: ResNet-18 scored 0.974 AUC in-distribution and was at chance on real forgeries,
  so it was retired.
- Calibrated thresholds did not transfer from a 4k benchmark to the 285k live index (36 % of genuine punks
  failed), which is why every change is re-checked against the live index.
