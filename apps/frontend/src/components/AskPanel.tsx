import { useRef, useState, type FormEvent } from "react";
import { ask, type AskResponse, type Citation } from "../services/api";
import { SourcePassage } from "./SourcePassage";

const MAX_CHARS = 1000;

type State =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "answered"; answer: AskResponse };

/**
 * Ask a question and inspect the evidence. Per ADR 005 the claims, each with
 * its citations, are the answer; the summary is orientation only, and the
 * limitations are always shown.
 */
export function AskPanel() {
  const [question, setQuestion] = useState("");
  const [state, setState] = useState<State>({ kind: "idle" });
  const [opened, setOpened] = useState<Citation | null>(null);
  const controller = useRef<AbortController | null>(null);

  const trimmed = question.trim();

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!trimmed || state.kind === "loading") return;
    controller.current?.abort();
    const current = new AbortController();
    controller.current = current;
    setOpened(null);
    setState({ kind: "loading" });
    try {
      const result = await ask(trimmed, { signal: current.signal });
      setState(
        result.ok
          ? { kind: "answered", answer: result.value }
          : { kind: "error", message: result.message },
      );
    } catch {
      // Aborted by a newer request.
    }
  }

  return (
    <section className="card ask" aria-labelledby="ask-heading">
      <h2 id="ask-heading">Ask the runbooks</h2>
      <form onSubmit={onSubmit}>
        <label htmlFor="question">Question</label>
        <textarea
          id="question"
          value={question}
          maxLength={MAX_CHARS}
          rows={3}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="How does the checkout service get a shipping quote?"
        />
        <button type="submit" disabled={!trimmed || state.kind === "loading"}>
          {state.kind === "loading" ? "Asking…" : "Ask"}
        </button>
      </form>

      <div aria-live="polite">
        {state.kind === "error" && (
          <p className="error" role="alert">
            {state.message}
          </p>
        )}
        {state.kind === "answered" && (
          <AnswerView answer={state.answer} opened={opened} onOpen={setOpened} />
        )}
      </div>

      {opened && <SourcePassage key={opened.chunk_id} citation={opened} onClose={() => setOpened(null)} />}
    </section>
  );
}

interface AnswerProps {
  answer: AskResponse;
  opened: Citation | null;
  onOpen: (citation: Citation) => void;
}

function AnswerView({ answer, opened, onOpen }: AnswerProps) {
  return (
    <div className="answer" data-testid="answer">
      {answer.abstained ? (
        <p className="badge badge-unavailable">Not enough evidence to answer</p>
      ) : (
        <p className="badge badge-ready">Answer from cited sources</p>
      )}

      {answer.summary && (
        <p className="summary">
          <span className="muted">Summary (orientation only): </span>
          {answer.summary}
        </p>
      )}

      {answer.claims.length > 0 && (
        <ol className="claims">
          {answer.claims.map((claim, i) => (
            <li key={i}>
              <span>{claim.text}</span>{" "}
              {claim.citations.map((c) => (
                <button
                  key={c.chunk_id}
                  type="button"
                  className={`cite${opened?.chunk_id === c.chunk_id ? " cite-open" : ""}`}
                  aria-pressed={opened?.chunk_id === c.chunk_id}
                  aria-label={`Open source ${c.label}: ${c.title}, lines ${c.start_line}–${c.end_line}`}
                  onClick={() => onOpen(c)}
                >
                  {c.label}
                </button>
              ))}
            </li>
          ))}
        </ol>
      )}

      <div className="limitations">
        <h3>Limitations</h3>
        {answer.limitations.length > 0 ? (
          <ul>
            {answer.limitations.map((l, i) => (
              <li key={i}>{l}</li>
            ))}
          </ul>
        ) : (
          <p className="muted">None reported.</p>
        )}
      </div>

      <p className="muted small">
        Models: {answer.llm_model ?? "none (no evidence retrieved)"} · {answer.embedding_model}
      </p>
    </div>
  );
}
