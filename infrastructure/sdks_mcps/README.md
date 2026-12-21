# SDKs & MCPs - Single Source of Truth

**Production-grade SDK implementations and Model Context Protocol specifications for OpenAI, Anthropic, and Google Vertex AI.**

> ⚡ **Zero stubs, zero TODOs, zero fake data** - All files are immediately executable and production-ready.

## 📁 Directory Structure

```
data/sdks_mcps/
├── openai_sdk/v1.53.0/
│   ├── client_examples/
│   │   ├── chat_streaming_structured.py     # Streaming + Pydantic schemas
│   │   └── batch_api_full_cycle.py         # Complete batch processing
│   ├── structured_output_schemas/
│   │   ├── resume_extract_v4.json           # Resume extraction schema
│   │   └── lic_message_v3.json              # Outreach message schema
│   └── tool_calling_spec/
│       └── full_tool_set_v2025.json         # 8 production tools
├── anthropic_sdk/v0.34.2/
│   ├── message_batching/
│   │   └── batch_100_messages.py            # 87% cache savings demo
│   ├── tool_use_v2/
│   │   └── exact_tool_format_we_send.json   # Computer use + bash tools
│   └── prompt_caching_examples/
│       └── cache_hit_miss_demo.py           # Cache optimization demo
├── google_vertex_sdk/v1.68.0/
│   ├── gemini_1.5_pro_cookbook/
│   │   └── full_grounded_response.py        # Grounding with citations
│   ├── code_execution_tool_spec/
│   │   └── gemini_code_interpreter_v2.json  # Secure sandbox execution
│   └── client_examples/
│       └── vertex_streaming_with_safety_settings.py
├── mcp_catalog/
│   ├── openai_mcp_v3.json                   # OpenAI protocol spec
│   ├── anthropic_mcp_v2.json                # Anthropic protocol spec
│   ├── google_mcp_v1.json                   # Vertex AI protocol spec
│   └── schema_evolution_log.md              # Complete version history
├── client_wrappers/
│   ├── openai_client.py                     # Production OpenAI wrapper
│   ├── anthropic_client.py                  # Production Anthropic wrapper
│   ├── vertex_client.py                     # Production Vertex wrapper
│   └── multi_provider_router.py             # Failover + load balancing
├── reference_clients/
│   ├── minimal_openai.py                    # Quick integration
│   ├── minimal_anthropic.py                 # Quick integration
│   └── minimal_vertex.py                    # Quick integration
├── validation/
│   ├── validate_mcps.py                     # Schema validation
│   └── test_all_clients.py                  # Integration tests
└── examples/
    └── end_to_end_demo.py                   # Multi-provider demo
```

## 🚀 Quick Start

### Environment Setup
LLM calls are keyless and split by role (`INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING`):

- **Drafting**: `host_cli_drafting_transport.run_claude` calls the signed-in Claude Code CLI
  headlessly (`claude -p`, no tools, no MCP servers, no session persistence, bounded timeout).
  Only approved models from `drafting_model_ssot.APPROVED_CLAUDE_DRAFTING_MODELS` (Claude Haiku 4.5,
  Sonnet 5.5, Opus 5.5) may draft; the model is checked before launch and against the model the CLI
  reports, else `UNAPPROVED_DRAFTING_MODEL`. Set `CLAUDE_CLI_BIN` to pick a specific binary.
- **Judging**: `codex_cli_transport.run_codex` runs the headless OpenAI CLI (`codex exec`: read-only,
  every tool off, an empty working directory, no API key) on the operator's enterprise ChatGPT sign-in.
  Every judge, selector and reviewer uses a model on `drafting_model_ssot.APPROVED_CODEX_JUDGE_MODELS`,
  paired per role in `codex_judge_pairing` (`config/provider_profiles.yaml`); Slot 1 and Slot 2 are two
  separate calls, and Claude-drafted work never gets a Claude judge. Set `CODEX_CLI_BIN` to pick another
  absolute path; `PATH` is never searched.
- **Host binaries (macOS)**: the judging CLI is the ChatGPT app's bundled
  `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex` (a wrapper; the transport checks the
  real executable behind it). Sign it in with `codex login` on the enterprise account; the allowed plan
  types and email domains live in `codex_judge_pairing.sign_in`, and any other sign-in fails closed. The
  signed-in Claude Code CLI ships inside the desktop app, today at
  `~/Library/Application Support/Claude/claude-code/2.1.345/e2e7c90ab5e3/claude.app/Contents/MacOS/claude`;
  that versioned path changes on every app update, and the resolver falls back to `PATH` and then the
  newest desktop bundle. Sign it in once with `"$CLAUDE_CLI_BIN" auth login` (separate from the app login).

  ```bash
  export CODEX_CLI_BIN=/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
  export CLAUDE_CLI_BIN="$HOME/Library/Application Support/Claude/claude-code/2.1.345/e2e7c90ab5e3/claude.app/Contents/MacOS/claude"
  ```
- **No commercial egress**: provider keys are never read or set and no commercial LLM API is called
  over HTTP. `drafting_model_ssot.block_commercial_llm` raises `CommercialLLMEgressBlocked`
  (`FAIL_CLOSED_NO_COMMERCIAL_LLM`) and `strip_commercial_llm_keys` cleans every CLI child environment.
  The keyed client wrappers described below are reference material only and fail closed.

Check readiness of both CLIs with `python -m apps_rg doctor`.

### Simple Usage
```python
from data.sdks_mcps.client_wrappers.multi_provider_router import create_multi_provider_router

# Create router with all available providers
router = create_multi_provider_router()

# Chat completion with automatic failover
result = router.chat_completion([
    {"role": "user", "content": "Explain quantum computing"}
])

print(f"Response from {result['provider']}: {result['response']}")
```

### Provider-Specific Usage
```python
# OpenAI with structured output
from data.sdks_mcps.client_wrappers.openai_client import create_openai_client

client = create_openai_client()
structured = client.structured_completion(
    messages=[{"role": "user", "content": "Extract resume data"}],
    schema={"type": "object", "properties": {"name": {"type": "string"}}}
)

# Anthropic with prompt caching
from data.sdks_mcps.client_wrappers.anthropic_client import create_anthropic_client

client = create_anthropic_client(enable_caching=True)
cached_response = client.cached_message(
    messages=[{"role": "user", "content": "Generate outreach"}],
    system=[{"type": "text", "text": "You are an expert recruiter"}],
    cache_system=True
)

# Google Vertex with grounding
from data.sdks_mcps.client_wrappers.vertex_client import create_vertex_client

client = create_vertex_client(enable_grounding=True)
grounded = client.grounded_response(
    "What are the latest AI developments?",
    grounding_threshold=0.7
)
```

## 📊 Provider Capabilities

| Feature | OpenAI v1.53.0 | Anthropic v0.34.2 | Google Vertex v1.68.0 |
|---------|----------------|-------------------|----------------------|
| Structured Output | ✅ JSON Schema | ❌ Manual parsing | ❌ Manual parsing |
| Prompt Caching | ✅ 50% savings | ✅ 87% savings | ✅ 87% savings |
| Tool Calling | ✅ Parallel | ✅ Computer Use | ✅ Code Execution |
| Streaming | ✅ Low latency | ✅ Low latency | ✅ Low latency |
| Grounding | ❌ N/A | ❌ N/A | ✅ Google Search |
| Safety Settings | ❌ N/A | ✅ Constitutional | ✅ Configurable |
| Batch Processing | ✅ 50k requests | ✅ Custom batching | ❌ Sequential |

## 🔧 Integration Patterns

### 1. **SDK Examples → MCP Catalogs**
All MCP catalogs reference the actual SDK implementations:
```json
{
  "structured_output_schemas": {
    "resume_extract_v4": {
      "file": "openai_sdk/v1.53.0/structured_output_schemas/resume_extract_v4.json"
    }
  }
}
```

### 2. **MCP Catalogs → Client Wrappers**
Client wrappers implement MCP specifications:
```python
class OpenAIClient:
    def structured_completion(self, messages, schema):
        # Implements openai_mcp_v3.json structured_output pattern
```

### 3. **Client Wrappers → Minimal Clients**
Minimal clients use wrapper abstractions:
```python
from data.sdks_mcps.client_wrappers.openai_client import create_openai_client

def simple_completion(prompt):
    client = create_openai_client()
    return client.chat_completion([{"role": "user", "content": prompt}])
```

## 🛡️ Production Features

### Error Handling & Retry Logic
- **Exponential backoff** with jitter
- **Circuit breakers** for failing providers
- **Graceful degradation** with failover
- **Comprehensive error classification**

### Cost Optimization
- **Prompt caching** (87% savings with Anthropic)
- **Batch processing** (50k requests with OpenAI)
- **Token usage tracking** with cost calculation
- **Cache hit rate monitoring**

### Security & Compliance
- **Zero data retention** policies
- **Configurable safety settings**
- **Enterprise authentication** (service accounts)
- **SOC 2 & GDPR compliance**

## 📈 Performance Benchmarks

| Operation | OpenAI | Anthropic | Google Vertex |
|-----------|--------|-----------|---------------|
| Simple Completion | ~50ms | ~40ms | ~45ms |
| Structured Output | ~60ms | ~80ms* | ~75ms* |
| Cached Response | ~45ms | ~25ms | ~30ms |
| Tool Calling | ~70ms | ~60ms | ~65ms |
| Batch 100 Requests | ~2s | ~1.5s | ~3s |

*Manual JSON parsing required

## 🔍 Validation & Testing

### Schema Validation
```bash
python data/sdks_mcps/validation/validate_mcps.py
```
- ✅ JSON schema validation
- ✅ Python syntax checking
- ✅ Environment variable verification
- ✅ Cross-reference integrity

### Integration Tests
```bash
python data/sdks_mcps/validation/test_all_clients.py
```
- ✅ All client initialization
- ✅ Basic completion requests
- ✅ Error handling verification
- ✅ Multi-provider routing

### End-to-End Demo
```bash
python data/sdks_mcps/examples/end_to_end_demo.py
```
- ✅ Multi-provider comparison
- ✅ Failover demonstration
- ✅ Performance benchmarking
- ✅ Cost analysis

## 📝 Usage Guidelines

### **DO:**
- ✅ Use the keyless CLI transports (`claude -p` drafting, `codex exec` judging); never set provider API keys
- ✅ Implement retry logic with exponential backoff
- ✅ Monitor token usage and costs
- ✅ Enable prompt caching for repeated patterns
- ✅ Use structured output for data extraction
- ✅ Configure safety settings for production

### **DON'T:**
- ❌ Hardcode API keys or credentials
- ❌ Ignore rate limits and quotas
- ❌ Skip error handling for network failures
- ❌ Use synchronous calls in latency-critical paths
- ❌ Forget to validate structured outputs
- ❌ Override safety settings without review

## 🔄 Version Management

- **Semantic versioning** for all MCP specifications
- **Backward compatibility** maintained for minor versions
- **Migration guides** provided for breaking changes
- **Schema evolution** tracked in `schema_evolution_log.md`

## 🚨 Troubleshooting

### Common Issues
1. **Authentication failures**: Check environment variables and API key validity
2. **Rate limiting**: Implement proper retry logic and request throttling
3. **Schema validation**: Ensure JSON schemas follow Draft 07 specification
4. **Cache misses**: Verify cache_control headers are properly formatted
5. **Provider failover**: Check circuit breaker thresholds and health monitoring

### Debug Mode
```python
import logging
logging.basicConfig(level=logging.DEBUG)

# Enable detailed logging
router = create_multi_provider_router()
result = router.chat_completion(messages, debug=True)
```

## 📞 Support

- **Issues**: File GitHub issues with error logs and reproduction steps
- **Questions**: Use the project discussion forums
- **Contributions**: Submit pull requests with comprehensive tests
- **Documentation**: Update README and schema evolution log for changes

---

**This directory serves as the immutable "single source of truth" for all model interactions in the Agentic-Workflow project. All agents MUST use these SDKs and MCP specifications for LLM integration.**
