import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  ApiError,
  reviewPullRequest,
  type ReviewComment,
  type ReviewReply,
  type Severity,
} from "@/lib/api";

const SEVERITY_STYLE: Record<Severity, { label: string; className: string }> = {
  high: { label: "high", className: "border-rose-500/40 bg-rose-500/10 text-rose-300" },
  medium: { label: "medium", className: "border-amber-500/40 bg-amber-500/10 text-amber-300" },
  low: { label: "low", className: "border-sky-500/40 bg-sky-500/10 text-sky-300" },
};

const SEVERITY_ORDER: Record<Severity, number> = { high: 0, medium: 1, low: 2 };

function CommentCard({ comment }: { comment: ReviewComment }) {
  const severity = SEVERITY_STYLE[comment.severity] ?? SEVERITY_STYLE.low;
  return (
    <li className="min-w-0 rounded-lg border border-white/10 bg-white/[0.03] p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span
          className={`rounded border px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide ${severity.className}`}
        >
          {severity.label}
        </span>
        <code className="min-w-0 break-all font-mono text-xs text-slate-300">
          {comment.file}:{comment.line}
        </code>
        {comment.author ? (
          <span className="text-[10px] text-slate-500">via {comment.author}</span>
        ) : null}
      </div>
      <p className="mt-2 text-sm text-slate-200">{comment.problem}</p>
      {comment.evidence ? (
        <pre className="mt-2 min-w-0 overflow-x-auto rounded bg-black/30 p-2 text-[11px] leading-relaxed text-slate-400">
          <code>{comment.evidence}</code>
        </pre>
      ) : null}
    </li>
  );
}

export function ReviewPanel({ sessionId }: { sessionId?: string }) {
  const [prUrl, setPrUrl] = useState("");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [reply, setReply] = useState<ReviewReply | null>(null);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    const url = prUrl.trim();
    if (!url || running) return;

    setRunning(true);
    setError("");
    setReply(null);
    try {
      setReply(await reviewPullRequest(url, sessionId));
    } catch (caught) {
      setError(
        caught instanceof ApiError ? caught.message : "The review failed.",
      );
    } finally {
      setRunning(false);
    }
  }

  const sorted = reply
    ? [...reply.comments].sort(
        (a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity],
      )
    : [];

  return (
    <section className="min-w-0 rounded-xl border border-white/10 bg-white/[0.02] p-4">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-medium text-slate-200">Review a PR</h2>
        <span className="text-[11px] text-slate-500">
          {sessionId
            ? "will use the indexed repo for context"
            : "index a repo first for caller and test context"}
        </span>
      </header>

      <form onSubmit={onSubmit} className="mt-3 flex min-w-0 flex-col gap-2 sm:flex-row">
        <Input
          value={prUrl}
          onChange={(event) => setPrUrl(event.target.value)}
          placeholder="https://github.com/owner/repo/pull/123"
          aria-label="GitHub pull request URL"
          disabled={running}
          className="min-w-0 flex-1 font-mono text-xs"
        />
        <Button type="submit" disabled={running || !prUrl.trim()}>
          {running ? "Reviewing…" : "Review"}
        </Button>
      </form>

      {running ? (
        <p className="mt-3 text-xs text-slate-400">
          Running the agents. This is several model calls, so it takes longer
          than a question.
        </p>
      ) : null}

      {error ? (
        <p className="mt-3 rounded border border-rose-500/30 bg-rose-500/10 p-2 text-xs text-rose-300">
          {error}
        </p>
      ) : null}

      {reply ? (
        <div className="mt-4 min-w-0">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-[11px] text-slate-500">
            <span className="text-slate-300">{reply.pull_request}</span>
            <span>{reply.units_reviewed.length} unit(s) reviewed</span>
            <span>{reply.usage.calls} model calls</span>
            <span>{reply.usage.total_tokens.toLocaleString()} tokens</span>
            <span>{reply.wall_seconds.toFixed(1)}s</span>
            {/* Said plainly: a review without repo context cannot see callers,
                so it cannot judge whether a signature change breaks anything. */}
            <span className={reply.had_repo_context ? "text-emerald-400" : "text-amber-400"}>
              {reply.had_repo_context ? "with repo context" : "diff only"}
            </span>
          </div>

          {reply.title ? (
            <p className="mt-1 truncate text-xs text-slate-400">{reply.title}</p>
          ) : null}

          {sorted.length === 0 ? (
            <p className="mt-3 text-sm text-slate-400">
              No defects found.
            </p>
          ) : (
            <ul className="mt-3 flex min-w-0 flex-col gap-2">
              {sorted.map((comment, index) => (
                <CommentCard key={`${comment.file}:${comment.line}:${index}`} comment={comment} />
              ))}
            </ul>
          )}

          {reply.units_skipped.length > 0 ? (
            <p className="mt-3 text-[11px] text-slate-500">
              Skipped as cosmetic: {reply.units_skipped.join(", ")}
            </p>
          ) : null}

          {reply.warnings.length > 0 ? (
            <ul className="mt-2 flex flex-col gap-1 text-[11px] text-amber-400/80">
              {reply.warnings.map((warning, index) => (
                <li key={index}>{warning}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
