# Client intro kit

A 4-page proposal, an architecture diagram and an intro email for presenting the
Amazon.ae Product Data API.

## Files

- `config.json` — everything client-specific lives here.
- `proposal.html` — A4 proposal template with placeholders.
- `architecture.svg` — editable technical diagram (also used in the PDF).
- `intro-email.md` — short email template.
- `build.py` — fills the placeholders, copies the diagram and optionally renders a PDF.
- `out/` — generated files (safe to delete and rebuild).

## Quick start

1. Edit `config.json`: client name, your company, contact details and pricing.
2. Build:

```bash
python3 client-kit/build.py
```

This writes:

```text
client-kit/out/Amazon-AE-Product-API-Proposal.html
client-kit/out/Amazon-AE-Product-API-Proposal.pdf   (if WeasyPrint is installed)
client-kit/out/architecture.svg
client-kit/out/intro-email.md
```

If the PDF step says WeasyPrint is missing, either install it:

```bash
python3 -m pip install weasyprint
```

or open the HTML in a browser and use **Print → Save as PDF** with:
- paper: A4
- margins: none
- background graphics: on

## What to customize before sending

- **Pricing:** `price_pilot`, `price_growth`, `price_scale`, `price_search`.
  Keep the volumes realistic; the service is capacity-limited by proxy IP budgets.
- **Client name and date:** `client_name`, `date`.
- **Contact block:** `company_name`, `contact_name`, `contact_email`, `website`.
- **Compliance:** the proposal already states that the client is responsible for
  complying with Amazon’s terms and applicable law. Keep that line unless your
  legal position says otherwise.

## Suggested pricing anchors

Use your own numbers; these are only starting points for the market:

- **Pilot:** a low fixed fee or free 14-day trial at 500–1,000 lookups/day.
- **Growth:** ~$500–1,500/month at 5,000 lookups/day, depending on support.
- **Scale:** custom, from ~$2,000–5,000/month for dedicated exits and higher volume.
- **Search/discovery add-on:** one-time build fee + a volume uplift.

The API’s hard daily ceiling is roughly 50–60 exit IPs × 150 requests/IP ≈ 7,500–9,000
fresh fetches/day. Sell 4,000–5,000/day as the safe sustained number; cache hits are free.

## Talk track (10-minute demo)

1. Resolve one live ASIN — show price, variant, shipping and Prime.
2. Resolve it again — show the cache hit and latency drop.
3. Open the admin console — show exit IPs, usage, cooldowns and block lab.
4. Show the architecture diagram — explain “rotation on block, not every request”.
5. Ask for expected daily volume, categories and whether search/discovery is needed.
6. Close with the two-week pilot and the 30-minute follow-up.

## Notes

- The PDF is generated locally; no client data leaves the machine.
- The diagram is SVG, so you can edit labels/colors in any vector editor.
- The proposal deliberately avoids promising “unlimited” access. Keep fair-use
  language in the contract.
