import { AskPanel } from "./components/AskPanel";
import { ReadinessStatus } from "./components/ReadinessStatus";

export function App() {
  return (
    <main className="page">
      <header>
        <h1>CloudOps AI</h1>
        <p className="stage">Week 2: ingestion and basic RAG</p>
      </header>
      <p>
        Ask questions about the OpenTelemetry Demo document corpus. Answers quote the indexed
        documents and cite each passage; when the evidence is not enough, the system says so
        instead of guessing. This build uses mock providers, so answers are extractive quotes, not
        model-written text.
      </p>
      <AskPanel />
      <ReadinessStatus />
    </main>
  );
}
