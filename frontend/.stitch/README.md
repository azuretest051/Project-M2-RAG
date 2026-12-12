# Stitch design — HDFC Mutual Fund FAQ

Reference design for **HDFC MF Facts** (facts-only chat UI).

| Field | Value |
|-------|--------|
| Stitch project | `projects/822141168980751638` (HDFC Mutual Fund FAQ) |
| Title slug | `stitch_hdfc_mutual_fund_faq` |
| Device | Desktop chat (welcome + conversation composite) |
| Screenshot | `desktop_welcome.png` |

## Design tokens (implemented in `../styles.css`)

- Font: Manrope
- Accent (HDFC red): `#ED1C24` / `#E71520`
- User bubble: `#131B2E`
- Canvas: cool gray + 20px dot grid
- Radius: 12px (chips/disclaimer pills: full)

## Sync

1. Enable the **stitch** MCP server in Cursor (see `.cursor/mcp.json`).
2. `list_screens` / `download_file` for HTML + screenshots.
3. Ask the agent to re-apply differences to `frontend/`.

Until MCP is connected in-session, treat `desktop_welcome.png` + live `frontend/` as the source of truth.
