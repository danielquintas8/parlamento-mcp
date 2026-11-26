# parlamento-mcp

An MCP server that gives any agent the official record of Portugal's parliament, the Assembleia da República: what was proposed, how each party voted, what was said in the debate, and the vote statements in which parties explain their vote. It returns the published text and never a summary, so your agent reads the sources and discusses them with you.

## What it answers

- Which initiatives exist on a subject, who proposed them, and where each one stands.
- How every party voted on each of them, at each stage, in plenary and in committee.
- Why: the bill's own statement of reasons, the committee reports and opinions, the speeches of the plenary debate, and the oral and written vote statements of the sitting.

## Tools

| Tool | Returns |
| --- | --- |
| `search_initiatives` | Initiatives matching words in the title, a type, an author or an entry date. |
| `get_initiative` | One initiative with its text link, every phase, committee documents, opinions received, votes and debates. |
| `list_votes` | Votes with each party's position. Filter by date, party and position, result, phase or title. |
| `get_vote` | One vote, the initiatives it decided and the Diário issue of the sitting. |
| `get_debate` | Who spoke on an initiative (party, government role, video) and the Diário text of those pages. For a sitting with no speaker list yet, the Diário issue that holds it. |
| `get_vote_statements` | The oral and written vote statements of one sitting, as printed in its Diário. |
| `read_diario` | Any page range of a Diário da Assembleia da República, I série, issue. |
| `read_document` | The text of any linked parlamento.pt document, such as a bill or a committee report. |
| `data_status` | How current the local copy is. |

Long texts come back in windows. Call the tool again with `offset` set to the returned `next_offset` until it is null. Page markers such as `[página 12]` let the agent cite the exact page.

## Sources

Everything comes from the Assembleia da República itself.

- The initiatives file of the [open-data portal](https://www.parlamento.pt/Cidadania/Paginas/DadosAbertos.aspx) gives initiatives, phases, votes with each party's position, committee documents and the list of speakers with their Diário pages. It is downloaded once a day and indexed in SQLite.
- The Diário da Assembleia da República, I série, gives the full text of each plenary sitting. The server reads it from the open-data portal when the issue is there, and otherwise from the PDF that parliament links on its [Série I page](https://www.parlamento.pt/DAR/Paginas/DAR1Serie.aspx).

## Limits

- The Diário of a sitting is published some weeks after it. Until then a vote has its result and positions but no debate text or vote statements. In November 2026 the newest Diário recorded the sitting of 28 October, while votes reached 24 November.
- The open data lists the speakers of a debate even later than the Diário appears. In November 2026 its newest speakers were from the sitting of 9 October. For a debate with no speaker list, `get_debate` names the Diário issue that holds the whole sitting, or says that it is not published yet.
- No official source gives the debate text sooner. The parliament's video archive and its interventions dataset stop at the same weeks. Only the live broadcast is current, and the server does not transcribe it.
- Vote statements belong to a sitting, not to a single vote. The tool returns the statement sections of the sitting, and the agent finds the part about the bill in question.
- Deputies may announce a written statement and not deliver it on time, so many votes have none.
- Plenary votes are recorded by parliamentary group. An entry such as `77-PSD` is a counted group, and a name is a deputy who voted apart from the group.
- Only documents hosted on parlamento.pt can be read.

## Install

Requires Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/danielquintas8/parlamento-mcp.git
cd parlamento-mcp
uv sync
uv run parlamento-mcp refresh        # optional: download and index the current legislature now (about a minute)
```

Add it to Claude Code:

```bash
claude mcp add parlamento -- uv --directory /path/to/parlamento-mcp run parlamento-mcp
```

Any other MCP client works the same way: run `uv --directory /path/to/parlamento-mcp run parlamento-mcp` as a stdio server.

The default legislature is XVII. Every tool takes a `legislature` argument such as `XVI`. Downloads and indexes are kept in `~/.cache/parlamento-mcp`, or in the folder named by `PARLAMENTO_MCP_CACHE`.

## Development

```bash
uv run pytest
```

## Licence

MIT. The data is published by the Assembleia da República, which allows reuse with attribution to the Assembleia da República.
