import { useEffect, useState } from "react";
import { fetchSource, type Citation, type Result, type SourceChunk } from "../services/api";

/** null while loading. */
type State = Result<SourceChunk> | null;

/** Only http(s) links are rendered, so a stored URL can never become a script link. */
export function safeHttpUrl(value: string): string | null {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}

function ExternalLink({ href, children }: { href: string; children: string }) {
  const safe = safeHttpUrl(href);
  if (!safe) return null;
  return (
    <a href={safe} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

interface Props {
  citation: Citation;
  onClose: () => void;
}

/**
 * The exact stored passage behind a citation. The text is shown as plain text
 * (React escapes it); Markdown is not rendered and raw HTML is never injected.
 */
export function SourcePassage({ citation, onClose }: Props) {
  // The parent keys this component by chunk_id, so a new citation remounts it
  // and starts again from the loading state.
  const [state, setState] = useState<State>(null);

  useEffect(() => {
    const controller = new AbortController();
    fetchSource(citation.chunk_id, controller.signal).then(setState, () => {
      // Aborted when another citation is opened or the panel closes.
    });
    return () => controller.abort();
  }, [citation.chunk_id]);

  return (
    <section className="card source" aria-labelledby="source-heading" aria-live="polite">
      <div className="source-header">
        <h3 id="source-heading">
          [{citation.label}] {citation.title}
        </h3>
        <button type="button" onClick={onClose}>
          Close
        </button>
      </div>
      {state === null && <p className="muted">Loading source…</p>}
      {state && !state.ok && (
        <p className="error" role="alert">
          {state.message}
        </p>
      )}
      {state?.ok && (
        <>
          <dl className="meta">
            <dt>Section</dt>
            <dd>{state.value.heading_path.join(" › ") || "(document start)"}</dd>
            <dt>Lines</dt>
            <dd>
              {state.value.start_line}–{state.value.end_line} of{" "}
              <code>{state.value.document.source_key}</code>
            </dd>
            <dt>Version</dt>
            <dd>
              <code>{state.value.version.source_revision.slice(0, 12)}</code> ·{" "}
              {state.value.version.license}
            </dd>
          </dl>
          <pre className="passage" data-testid="source-text">
            {state.value.text}
          </pre>
          <p className="links">
            <ExternalLink href={state.value.document.source_url}>Original page</ExternalLink>{" "}
            <ExternalLink href={state.value.version.source_file_url}>
              Source file at this revision
            </ExternalLink>
          </p>
          <p className="muted small">{state.value.version.attribution}</p>
        </>
      )}
    </section>
  );
}
