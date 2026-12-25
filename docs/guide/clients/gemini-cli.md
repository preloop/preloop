# Gemini CLI Reference

Editions: Preloop (open source), Preloop Cloud, Preloop Enterprise. Unless stated otherwise, everything on this page ships in open-source Preloop.

Complete guide to using Gemini CLI with Preloop's Safety Layer.

---

## Overview

**Gemini CLI** is Google's open-source terminal AI agent. It supports MCP out of the box, making it simple to connect to Preloop's Safety Layer.

---

## Installation

```bash
npm install -g @google/gemini-cli
```

See the [official repo](https://github.com/google-gemini/gemini-cli) for other install options. Verify:

```bash
gemini --version
```

---

## Configuration

!!! tip "One-command alternative"
    `preloop agents onboard "gemini cli"` wires both the MCP firewall **and** gateway model routing automatically, with a config backup and live validation. The manual steps below cover MCP-only setup. See the [CLI Reference](../cli.md).

### Connect to Preloop

**Step 1: Get Your API Key**

Create a key with `mcp:read` and `mcp:write` using the
[client key setup instructions](../getting-started/connect-mcp-client.md#1-get-your-api-key).
Copy the key into the configuration below.

**Step 2: Add Preloop MCP Server**

Edit `~/.gemini/settings.json`:

```json
{
  "mcpServers": {
    "preloop": {
      "url": "https://preloop.ai/mcp/v1",
      "headers": {
        "Authorization": "Bearer YOUR_API_KEY_HERE"
      }
    }
  }
}
```

**Step 3: Verify Connection**

```bash
gemini
> /mcp
```

You should see `preloop` listed with available tools.

---

### Newer models

An agent allowed `google/gemini-3-pro` may also use newer `gemini-*-pro`
releases, but not previews. Run `preloop agents refresh "Gemini CLI"` to move
the model that onboarding wrote to the newest one in your account that the
agent may use. A model you chose yourself stays. See
[New model releases and blocked models](../concepts/subject-scoped-governance.md#new-model-releases-and-blocked-models).

## Usage

### Basic Usage

```bash
gemini
> Using @preloop tools, pay alice@example.com $500
```

The approval flow works the same as other clients:

1. Gemini sends tool call to Preloop
2. Preloop creates an approval request
3. You approve via dashboard, mobile, or email
4. Tool executes and result is returned

### Differences from Other Clients

| Feature | Gemini CLI | Claude Code |
|---------|-----------|-------------|
| **Provider** | Google | Anthropic |
| **Transport** | HTTP streaming | HTTP streaming |
| **Config location** | `~/.gemini/settings.json` | `~/.claude/settings.json` |
| **MCP support** | Native | Native |

---

## Automatic Discovery

Use the Preloop CLI to automatically detect Gemini CLI:

```bash
preloop agents discover
```

This scans `~/.gemini/settings.json` and inspects the local MCP and model configuration.

Discovery is the entry point for onboarding an existing Gemini CLI setup into Preloop:

- Existing MCP tools can be imported into your Preloop account when they can be represented there
- Existing AI model metadata can be imported or reused when the local configuration is compatible
- Supported managed rewrites can point Gemini CLI to the **Preloop Gateway** for model traffic and the **Preloop Tool Firewall** for governed MCP access

If you want discovery to stay non-mutating in scripts or CI, use the read-only flags supported by the Preloop CLI.

---
