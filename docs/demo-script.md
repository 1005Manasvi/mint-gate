# 2-minute demo: shot-by-shot script

Recorded by the owner (screen + MetaMask), Base Sepolia, on the live URL. Export as MP4 (for LinkedIn /
the README link) and as a ~20 s GIF of shots 3–6 for the README (`assets/demo.gif`, ≤ 8 MB:
`ffmpeg -i demo.mp4 -ss 00:20 -t 20 -vf "fps=10,scale=960:-1:flags=lanczos" assets/demo.gif`).

Preparation: a fresh MetaMask account with ~0.003 Base Sepolia ETH; browser at 1280×800, zoom 100 %,
bookmarks bar hidden; open the app once beforehand so the API and the worker are warm (scale to zero:
the first request after idle takes a few seconds, the first analysis up to ~1 minute).
Files: `backend/demo_samples/01_genuine_painting.png` (your "own" artwork), `04_ai_generated_art.png`,
`07_exact_copy_of_minted_nft.png`.

| # | Time | Screen | Do | Say (voice-over) |
|---|---|---|---|---|
| 1 | 0:00–0:10 | README on GitHub, scroll past the badges | – | "A blockchain proves who owns an NFT, not whether the art is original. Mint-Gate checks the artwork before it can be minted." |
| 2 | 0:10–0:22 | Live app, home page | Click **Connect wallet**, sign the SIWE message in MetaMask | "Artists sign in with their wallet. No password, and the server only trusts this signature." |
| 3 | 0:22–0:45 | Upload panel | Drop `01_genuine_painting.png`, sign the upload in MetaMask, wait for the report | "The wallet signs the file's hash, so the claim of authorship is provable. The worker runs provenance, AI-image, manipulation and copy checks against 285,000 indexed NFTs." |
| 4 | 0:45–1:00 | Report: PASS, scores per check | Hover over the checks; open "Advanced" for one second | "PASS. Every score and the policy version go into a report whose hash is signed as an EIP-712 verdict." |
| 5 | 1:00–1:20 | Mint panel → MetaMask → confirmations | Set royalty 5 %, click **Mint**, confirm | "The artist submits the signed verdict and mints in one transaction and pays the gas. The contract refuses any mint without a valid verdict." |
| 6 | 1:20–1:35 | Token page `/token/baseSepolia/...` | Click **Verify integrity**, all checks turn green | "Anyone can re-check the token: the browser reads the chain itself and recomputes the report hash. No trust in our server needed." |
| 7 | 1:35–1:50 | Upload `04_ai_generated_art.png` (or `07_...`) | Upload + sign; show FAIL with the reasons | "An AI-generated image fails, and that verdict is anchored on chain too, so it can't quietly be retried somewhere else." |
| 8 | 1:50–2:00 | `/explorer`: stats, policy history, Safe | Scroll slowly | "Policy changes go through a 2-of-3 Safe and a one-hour timelock, and disputes can revoke a token. Link in the description." |

Tips: record shots separately and cut out the waiting (keep one "analysing…" spinner of about 2 s); never show the
MetaMask seed phrase, the `.env` file or terminal windows; blur the wallet address if you prefer.
