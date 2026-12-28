<script lang="ts">
  import type { Part } from "@bright-factory/protocol";
  import Composer from "./Composer.svelte";
  import { useApi } from "./context.ts";
  import { approvalOpen, decisions, questionOpen, type Live } from "./live.ts";
  import Photo from "./Photo.svelte";
  import ToolCall from "./ToolCall.svelte";
  import { host, linkify, markdown, shortId } from "./ui.ts";

  let { part, live, plain = false }: { part: Part; live: Live; plain?: boolean } = $props();

  const { api } = useApi();

  let answered = $state(false);
  let busy = $state(false);
  let error = $state<string | null>(null);

  async function answer(sessionId: string, questionId: string, text: string) {
    await api.send(sessionId, [{ type: "text", text }], questionId);
    answered = true;
  }

  async function pick(sessionId: string, questionId: string, option: string) {
    busy = true;
    error = null;
    try {
      await answer(sessionId, questionId, option);
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    } finally {
      busy = false;
    }
  }

  async function decide(approvalId: string, decision: "approved" | "denied") {
    busy = true;
    error = null;
    try {
      await api.decide(live.sessionId, approvalId, decision);
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
      busy = false;
    }
  }
</script>

{#if part.type === "text" && !plain}
  <div class="md">{@html markdown(part.text)}</div>
{:else if part.type === "text"}
  <p class="text">
    {#each linkify(part.text) as run, i (i)}
      {#if run.url}<a href={run.url} target="_blank" rel="noopener noreferrer">{run.text}</a
        >{:else}{run.text}{/if}
    {/each}
  </p>
{:else if part.type === "link"}
  <a class="card" href={part.url} target="_blank" rel="noopener noreferrer">
    <span class="card-title">{part.title ?? part.url}</span>
    <span class="meta">{part.kind ? `${part.kind} · ` : ""}{host(part.url)}</span>
  </a>
{:else if part.type === "file"}
  {#if part.media_type?.startsWith("image/") && part.url.startsWith("/api/v1/photos/")}
    <Photo src={part.url} name={part.name} />
  {:else}
    <a class="card" href={part.url} target="_blank" rel="noopener noreferrer" download={part.name}>
      {#if part.media_type?.startsWith("image/")}
        <img src={part.url} alt={part.name} loading="lazy" />
      {/if}
      <span class="card-title">{part.name}</span>
      {#if part.media_type}<span class="meta">{part.media_type}</span>{/if}
    </a>
  {/if}
{:else if part.type === "artifact"}
  <a class="card" href={part.url} target="_blank" rel="noopener noreferrer">
    <span class="card-title">{part.title ?? "Artifact"}</span>
    <span class="meta">artifact · {host(part.url)}</span>
  </a>
{:else if part.type === "question"}
  {@const q = part}
  <div class="question">
    <span class="label">
      Question
      {#if q.session_id !== live.sessionId}
        from <a href="/sessions/{q.session_id}">
          {live.sessions[q.session_id]?.harness ?? "session"}
          {shortId(q.session_id)}
        </a>
      {/if}
    </span>
    <div class="md">{@html markdown(q.text)}</div>
    {#if !answered && questionOpen(live, q)}
      {#if q.options?.length}
        <div class="actions options">
          {#each q.options as option (option)}
            <button class="secondary" disabled={busy} onclick={() => pick(q.session_id, q.question_id, option)}
              >{option}</button
            >
          {/each}
        </div>
      {/if}
      <Composer
        placeholder={q.options?.length ? "Or answer in your own words" : "Answer"}
        onSend={(text) => answer(q.session_id, q.question_id, text)}
      />
      {#if error}<p class="error">{error}</p>{/if}
    {/if}
  </div>
{:else if part.type === "answer"}
  <div class="answer">
    <span class="label">Answer</span>
    <p class="text">{part.text}</p>
  </div>
{:else if part.type === "approval"}
  {@const a = part}
  {#if a.decision}
    <p class="decision decision-{a.decision}">{a.decision}: {a.action}</p>
  {:else}
    {@const call = a.tool_call_id ? live.toolCalls[a.tool_call_id] : undefined}
    <div class="approval">
      <span class="label">Approval</span>
      {#if call}<ToolCall {call} />{:else}<p class="text">{a.action}</p>{/if}
      {#if approvalOpen(live, a.approval_id)}
        <div class="actions">
          <button disabled={busy} onclick={() => decide(a.approval_id, "approved")}>Approve</button>
          <button class="secondary" disabled={busy} onclick={() => decide(a.approval_id, "denied")}
            >Deny</button
          >
        </div>
      {:else}
        <p class="meta">{decisions(live).get(a.approval_id) ?? "expired"}</p>
      {/if}
      {#if error}<p class="error">{error}</p>{/if}
    </div>
  {/if}
{:else if part.type === "status"}
  <p class="status">
    <a href="/sessions/{part.session_id}">Session {shortId(part.session_id)}</a>
    {part.status}
  </p>
{/if}
