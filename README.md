<!-- mcp-name: io.github.Code-Ninety/claude-bedrock-mcp-server -->

# AWS Bedrock MCP server for Claude

[![CI](https://github.com/Code-Ninety/claude-bedrock-mcp-server/actions/workflows/ci.yml/badge.svg)](https://github.com/Code-Ninety/claude-bedrock-mcp-server/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/Code-Ninety/claude-bedrock-mcp-server/blob/main/LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

This AWS Bedrock MCP server lets Claude Desktop, Claude Code and other MCP clients send prompts to Claude on Amazon Bedrock, search a Bedrock Knowledge Base, and stop when the session reaches a cost limit you set.

It is for developers who already use Claude through their own AWS account and want the same access from an MCP client.

Try it in Claude Code with one command:

```bash
claude mcp add claude-bedrock -- docker run --rm -i codeninety/claude-bedrock-mcp-server
```

It starts with sample data: six made-up policy texts and canned answers. No AWS account is needed and nothing is sent to AWS. For real answers you need an AWS account with access to a Claude model, see [Connect it to your AWS account](#connect-it-to-your-aws-account).

## What it does not do

- It does not cover every Claude model. Prices are built in for the Claude 3 Haiku, 3.5, 3.7, Sonnet 4 and Opus 4 families. A model without a price, such as Haiku 4.5 or Claude 5, is refused. Opus 4.7 and 4.8 do not work either, because the server always sends a temperature and those models no longer accept one.
- It does not read your AWS bill. The cost is worked out from the tokens of each Claude call. Knowledge Base searches and Bedrock Guardrails are not counted, and the total starts again at zero when the server restarts.
- It does not catch all personal data. It masks known patterns, not names or addresses.
- It does not create anything in AWS. The model access, Knowledge Base and guardrail have to exist.

If you only need to search a Knowledge Base, AWS has [its own MCP server for that](https://github.com/awslabs/mcp/tree/main/src/bedrock-kb-retrieval-mcp-server). If your whole workflow runs inside AWS, use [Amazon Bedrock Agents](https://docs.aws.amazon.com/bedrock/latest/userguide/agents.html).

## Tools

| Tool | What it does |
| --- | --- |
| `bedrock_converse_claude` | Sends a prompt to Claude on Bedrock and returns the answer, the tokens and the cost |
| `bedrock_retrieve_knowledge` | Returns matching passages from a Knowledge Base |
| `bedrock_grounded_rag` | Searches the Knowledge Base, lets Claude answer with cited passages, and scores the answer |
| `bedrock_evaluate_rag_response` | Scores an answer you already have against the passages it cites |
| `bedrock_get_budget_status` | Shows what the session has spent, what is left and the latest calls |

## Run the MCP server with Docker

```bash
docker run --rm -i codeninety/claude-bedrock-mcp-server
```

The server talks over standard input and output. Started by hand it prints nothing and waits for a client, so let your MCP client start it. For Claude Desktop, add this to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "claude-bedrock": {
      "command": "docker",
      "args": ["run", "--rm", "-i", "codeninety/claude-bedrock-mcp-server"]
    }
  }
}
```

## Install with pip or conda

```bash
pip install claude-bedrock-mcp-server
```

```bash
conda install -c conda-forge codeninety::claude-bedrock-mcp-server
```

Both install the command `claude-bedrock-mcp-server`. In the client settings above, use it as `command` and leave out `args`.

## Connect it to your AWS account

You need:

- AWS credentials that boto3 can find, with permission for `bedrock:InvokeModel`, and for `bedrock:Retrieve` and `bedrock:ApplyGuardrail` if you use those parts
- Access to a Claude model in your region
- The ID of a Knowledge Base, only for the two Bedrock Knowledge Base MCP tools

```bash
pip install "claude-bedrock-mcp-server[aws]"
```

```json
{
  "mcpServers": {
    "claude-bedrock": {
      "command": "claude-bedrock-mcp-server",
      "env": {
        "BEDROCK_MODE": "live",
        "AWS_REGION": "us-east-1",
        "BEDROCK_MODEL_ID": "global.anthropic.claude-sonnet-4-6",
        "BEDROCK_KNOWLEDGE_BASE_ID": "YOUR10CHARID",
        "BEDROCK_MAX_SESSION_USD": "5.00"
      }
    }
  }
}
```

Always set `BEDROCK_MODEL_ID`. The built-in default is Claude Sonnet 4, which AWS switched off on 14 October 2026. Replace `YOUR10CHARID` with your own ID or remove the line.

| Setting | Default | Meaning |
| --- | --- | --- |
| `BEDROCK_MODE` | `sandbox` | `sandbox` for sample data, `live` for AWS |
| `AWS_REGION` | `us-east-1` | AWS region |
| `BEDROCK_MODEL_ID` | Claude Sonnet 4 | Model or inference profile to call |
| `BEDROCK_KNOWLEDGE_BASE_ID` | none | Knowledge Base to search |
| `BEDROCK_GUARDRAIL_ID` | none | Your own Bedrock guardrail, applied to prompts and answers |
| `BEDROCK_GUARDRAIL_VERSION` | `DRAFT` | Version of that guardrail |
| `BEDROCK_MAX_SESSION_USD` | `5.00` | Cost limit for the session |
| `BEDROCK_MAX_TOKENS` | `1024` | Longest answer, in tokens |
| `BEDROCK_FAIL_CLOSED_ON_EVAL` | `false` | `true` returns an error instead of a cited answer that fails its score |

The rest are in [`.env.example`](https://github.com/Code-Ninety/claude-bedrock-mcp-server/blob/main/.env.example).

## Bedrock cost tracking and the session limit

Before each call the server works out the highest price the call can have: the prompt, counted as four characters per token, plus the longest answer allowed. If that would pass `BEDROCK_MAX_SESSION_USD`, the call is refused and nothing is sent. Afterwards the real token numbers from Bedrock replace the estimate. Calls that run at the same time share one total.

The prompt is an estimate, so a session can end slightly above the limit. Two prices differ from [what AWS charges](https://aws.amazon.com/bedrock/pricing/): Opus 4.5 and 4.6 are counted at the older, higher Opus 4 price, and the 10 percent that AWS adds for `us.` and `eu.` profiles of newer models is not included.

## What happens to a prompt

1. It is checked for common prompt injection phrases. A match stops the call. `bedrock_grounded_rag` checks the passages it found the same way before Claude sees them.
2. AWS access keys, bearer tokens, card numbers, IBANs, US social security numbers, Pakistani identity card numbers, email addresses and phone numbers are masked.
3. The cost limit is checked and the call goes to Bedrock, with your guardrail if you set one. Throttled calls are repeated up to three times.
4. The same patterns are masked in the answer.
5. One line of JSON goes to standard error: time, tool, model, cost, result and a hash of the input, never the prompt itself.

When a call is refused, the client may only show "Error executing tool". The reason is in that JSON line.

## Test RAG answers in CI

The package includes `bedrock-rag-eval`. It flags an answer that cites a passage that does not exist, turns a "must not" into a "must", or uses a number its source does not have. If a result is not the one you expected, it ends with exit code 1. It compares words and numbers and does not call a model, so it can miss a wrong answer that reuses the right words.

```bash
git clone https://github.com/Code-Ninety/claude-bedrock-mcp-server.git
cd claude-bedrock-mcp-server
pip install .
bedrock-rag-eval --dataset examples/golden_eval_set.jsonl
```

Each line of the file holds either an `answer` with its `chunks`, or a `query` that is run first. `expected_pass` says whether the answer should pass, so you can keep bad answers in the file too. Limits are set with `--min-faithfulness` and `--min-coverage`; `--json` prints the full result.

## Help and changes

[Issues](https://github.com/Code-Ninety/claude-bedrock-mcp-server/issues) | [Changelog](https://github.com/Code-Ninety/claude-bedrock-mcp-server/blob/main/CHANGELOG.md) | [Contributing](https://github.com/Code-Ninety/claude-bedrock-mcp-server/blob/main/CONTRIBUTING.md) | [Security](https://github.com/Code-Ninety/claude-bedrock-mcp-server/blob/main/SECURITY.md) | [MIT license](https://github.com/Code-Ninety/claude-bedrock-mcp-server/blob/main/LICENSE)

Code Ninety builds Claude systems on Amazon Bedrock, and two of them are live in US insurance. How a setup in your own AWS account works: [AI implementation partner](https://codeninety.com/services/ai-implementation-partner).

Maintained by [Code Ninety, Claude consulting](https://codeninety.com/services/anthropic-partner)
