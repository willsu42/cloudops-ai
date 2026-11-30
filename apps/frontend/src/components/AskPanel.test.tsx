import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { AskResponse, SourceChunk } from "../services/api";
import { AskPanel } from "./AskPanel";
import { safeHttpUrl } from "./SourcePassage";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const CHUNK = "3f2b1c9e-6a3d-4b8e-9c1a-2d4e5f6a7b8c";

const citation = {
  chunk_id: CHUNK,
  label: "S1",
  source_key: "otel-demo/quote-service",
  title: "Quote Service",
  heading_path: ["Quote Service", "Traces"],
  start_line: 10,
  end_line: 24,
};

const answered: AskResponse = {
  abstained: false,
  summary: "The quote service computes shipping cost.",
  claims: [{ text: "The quote service calculates the shipping costs.", citations: [citation] }],
  limitations: ["Mock provider: answers are extractive quotes."],
  retrieved: [],
  llm_model: "mock-extractive-v1",
  embedding_model: "mock-hash-v1",
};

const abstained: AskResponse = {
  abstained: true,
  summary: "",
  claims: [],
  limitations: ["The indexed documents do not contain enough evidence to answer this question."],
  retrieved: [],
  llm_model: "mock-extractive-v1",
  embedding_model: "mock-hash-v1",
};

const source: SourceChunk = {
  chunk_id: CHUNK,
  heading_path: ["Quote Service", "Traces"],
  start_line: 10,
  end_line: 24,
  text: "The quote service calculates the shipping costs.\n<script>alert(1)</script>",
  chunker_version: "md-heading-v1",
  embedding_model: "mock-hash-v1",
  document: {
    source_key: "otel-demo/quote-service",
    title: "Quote Service",
    kind: "service_doc",
    service: "quote",
    source_url: "https://opentelemetry.io/docs/demo/services/quote/",
  },
  version: {
    source_repository: "open-telemetry/opentelemetry.io",
    source_revision: "0123456789abcdef0123",
    source_file_url: "javascript:alert(1)",
    content_sha256: "ab".repeat(32),
    retrieved_on: "2026-11-20",
    license: "CC-BY-4.0",
    attribution: "OpenTelemetry Authors",
  },
};

async function askQuestion(text = "How is shipping cost calculated?") {
  await userEvent.type(screen.getByLabelText("Question"), text);
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
}

describe("AskPanel", () => {
  it("shows claims with citations, the summary as orientation, and limitations", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(200, answered)));
    render(<AskPanel />);
    await askQuestion();

    const answer = await screen.findByTestId("answer");
    expect(within(answer).getByText("Answer from cited sources")).toBeInTheDocument();
    expect(within(answer).getByText(answered.claims[0]!.text)).toBeInTheDocument();
    expect(within(answer).getByText(/orientation only/)).toBeInTheDocument();
    expect(within(answer).getByText(answered.limitations[0]!)).toBeInTheDocument();
    expect(within(answer).getByRole("button", { name: /Open source S1/ })).toBeInTheDocument();

    expect(fetch).toHaveBeenCalledWith(
      "/api/ask",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ question: "How is shipping cost calculated?" }),
      }),
    );
  });

  it("shows an abstention with its limitations and no claims", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(200, abstained)));
    render(<AskPanel />);
    await askQuestion("What caused the checkout failures last night?");

    const answer = await screen.findByTestId("answer");
    expect(within(answer).getByText("Not enough evidence to answer")).toBeInTheDocument();
    expect(within(answer).getByText(abstained.limitations[0]!)).toBeInTheDocument();
    expect(within(answer).queryAllByRole("button")).toHaveLength(0);
  });

  it.each([
    [503, { detail: "index not ready" }, /index is not ready/],
    [503, { detail: "database unavailable" }, /database is unavailable/],
    [502, { detail: "answer generation failed" }, /Answer generation failed/],
    [400, { detail: "unknown service: nope" }, /rejected: unknown service: nope/],
    [422, { detail: [{ msg: "too long" }] }, /between 1 and 1000/],
  ])("maps HTTP %i to a safe message", async (status, body, message) => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(status, body)));
    render(<AskPanel />);
    await askQuestion();
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("reports an unreachable API", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    render(<AskPanel />);
    await askQuestion();
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not reach the API.");
  });

  it("does not submit a blank question", async () => {
    vi.stubGlobal("fetch", vi.fn());
    render(<AskPanel />);
    await userEvent.type(screen.getByLabelText("Question"), "   ");
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("opens the cited passage as plain text with safe links only", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) =>
        input === "/api/ask" ? jsonResponse(200, answered) : jsonResponse(200, source),
      ),
    );
    render(<AskPanel />);
    await askQuestion();
    await userEvent.click(await screen.findByRole("button", { name: /Open source S1/ }));

    const text = await screen.findByTestId("source-text");
    expect(fetch).toHaveBeenCalledWith(`/api/sources/${CHUNK}`, expect.anything());
    expect(text).toHaveTextContent("<script>alert(1)</script>");
    expect(text.querySelector("script")).toBeNull();
    expect(screen.getByText("Quote Service › Traces")).toBeInTheDocument();
    expect(screen.getByText(/10–24 of/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Original page" })).toHaveAttribute(
      "href",
      source.document.source_url,
    );
    expect(screen.queryByRole("link", { name: /Source file/ })).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByTestId("source-text")).toBeNull();
  });

  it("explains a citation whose source is gone", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) =>
        input === "/api/ask"
          ? jsonResponse(200, answered)
          : jsonResponse(404, { detail: "source not found" }),
      ),
    );
    render(<AskPanel />);
    await askQuestion();
    await userEvent.click(await screen.findByRole("button", { name: /Open source S1/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/no longer available/);
  });
});

describe("safeHttpUrl", () => {
  it.each([
    ["https://example.com/a", "https://example.com/a"],
    ["http://example.com/", "http://example.com/"],
    ["javascript:alert(1)", null],
    ["data:text/html,hi", null],
    ["not a url", null],
  ])("%s -> %s", (input, expected) => {
    expect(safeHttpUrl(input)).toBe(expected);
  });
});
