import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { EquationFlowDiagram } from "../components/diagrams";
import {
  Badge,
  Button,
  Card,
  EquationBlock,
  ErrorNote,
  InfoNote,
  LoadingBlock,
  MetricCard,
  PageHeader,
  StatusBadge,
} from "../components/ui";

type SecondaryCheck = {
  name: string;
  expected: unknown;
  actual: unknown;
  verdict: string;
  note?: string;
};

type CardData = {
  equation_id: string;
  number: number;
  title: string;
  paper_section: string;
  paper_formula: string;
  paper_formula_latex: string;
  input_variables: { symbol: string; meaning: string; value: unknown }[];
  sample_input: Record<string, unknown>;
  sample_input_provenance: string;
  substitution: string;
  expected_value: number | null;
  expected_exact: string | null;
  expected_derivation: string;
  actual_value: number | null;
  actual_status: string;
  production_function: string;
  production_result: Record<string, any>;
  tolerance: number;
  verdict: string;
  explanation: string;
  notes: string[];
  secondary_checks: SecondaryCheck[];
};

type VerificationPayload = {
  demo_name: string;
  paper: { title: string; file: string };
  pair_used: Record<string, any>;
  read_only: boolean;
  db_writes: boolean;
  changes_nothing: string[];
  cards: CardData[];
  summary: { total: number; passed: number; failed: number; all_passed: boolean };
  test_evidence: { available: boolean; note?: string; data?: any };
};

function isNum(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

function fmtVal(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number") return v.toFixed(6);
  if (typeof v === "string") return v;
  return JSON.stringify(v);
}

function CardPanel({ card }: { card: CardData }) {
  const pass = card.verdict === "PASS";
  return (
    <Card title={`Eq. ${card.number} — ${card.title}`}>
      <div className="flex flex-wrap items-center gap-2 mb-3">
        <span className="font-display text-2xl text-wine">Eq. {card.number}</span>
        <Badge tone={pass ? "success" : "danger"}>{card.verdict}</Badge>
        <StatusBadge value={card.actual_status} />
      </div>
      <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Paper reference</p>
      <p className="text-sm text-ink-soft mb-1">{card.paper_section}</p>
      <p className="mono text-sm bg-paper-deep px-3 py-2 rounded-sm mb-3">{card.paper_formula}</p>
      <p className="mono text-sm text-ink-soft">{card.paper_formula_latex}</p>

      <div className="grid md:grid-cols-2 gap-4 text-sm">
        <div>
          <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Expected (independent)</p>
          <p className="mono text-sm mt-1">Value: <span className="font-semibold">{fmtVal(card.expected_value)}</span> {card.expected_exact ? <span className="text-xs">(exact {card.expected_exact})</span> : null}</p>
          <p className="text-xs text-ink-soft mt-2 italic">{card.expected_derivation}</p>
        </div>
        <div>
          <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Actual (production function)</p>
          <p className="mono text-sm mt-1">Value: <span className="font-semibold">{fmtVal(card.actual_value)}</span></p>
          <p className="text-xs text-ink-soft mt-2">Status: {card.actual_status}</p>
          <p className="text-xs text-ink-soft">Function: {card.production_function}</p>
        </div>
      </div>

      <div className="mt-4">
        <EquationBlock name="Eq. substitution" formula={card.substitution} />
      </div>

      <div className="grid md:grid-cols-2 gap-3 text-sm mt-4">
        <div>
          <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Inputs / variables</p>
          <ul className="mt-2 space-y-1 text-xs text-ink-soft">
            {card.input_variables.map((v) => (
              <li key={v.symbol} className="flex flex-wrap gap-1">
                <span className="mono font-semibold">{v.symbol}</span>
                <span className="text-ink-faint">=</span>
                <span>{fmtVal(v.value)}</span>
                <span className="text-ink-faint">({v.meaning})</span>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Sample input</p>
          <pre className="mt-2 bg-paper-deep px-3 py-2 rounded-sm text-xs mono text-ink-soft overflow-x-auto">{JSON.stringify(card.sample_input, null, 2)}</pre>
          <p className="text-[11px] text-ink-faint mt-1 italic">{card.sample_input_provenance}</p>
        </div>
      </div>

      <div className="mt-4 text-sm">
        <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Explanation</p>
        <p className="text-sm text-ink-soft mt-1">{card.explanation}</p>
        {card.notes.length > 0 && (
          <ul className="mt-2 text-xs text-ink-faint list-disc list-inside">
            {card.notes.map((n, i) => (<li key={i}>{n}</li>))}
          </ul>
        )}
      </div>

      {card.secondary_checks.length > 0 && (
        <div className="mt-4 border-t border-rule pt-3">
          <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Secondary checks</p>
          <ul className="mt-2 space-y-2">
            {card.secondary_checks.map((s, i) => (
              <li key={i} className="text-xs">
                <span className="font-semibold text-ink">{s.name}</span>
                <span className="text-ink-faint"> → expected {fmtVal(s.expected)} / actual {fmtVal(s.actual)} → </span>
                <Badge tone={s.verdict === "PASS" ? "success" : "danger"}>{s.verdict}</Badge>
              </li>
            ))}
          </ul>
        </div>
      )}
    </Card>
  );
}

export default function EquationVerification() {
  const [data, setData] = useState<VerificationPayload | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    api.get<VerificationPayload>("/equations/verification")
      .then(setData)
      .catch((e) => setErr(e.message))
      .finally(() => setLoading(false));
  }, []);

  if (loading) return <LoadingBlock label="Loading Equation Verification Demo…" />;
  if (err) return <ErrorNote message={err} />;
  if (!data) return <div className="text-sm text-ink-faint">No verification payload.</div>;

  const allPass = data.summary.all_passed && data.summary.failed === 0;

  return (
    <div>
      <PageHeader
        title="Equation Verification Demo"
        subtitle={`Independent check that every research equation is implemented, executes correctly and returns mathematically correct results. All seven equations are verified against the existing production functions — no formula was rewritten. Paper: ${data.paper?.title ?? "—"}`}
      />

      <div className="mb-6">
        <EquationFlowDiagram />
      </div>

      <div className="grid md:grid-cols-2 xl:grid-cols-4 gap-4 mb-6">
        <MetricCard label="Equations verified" value={data.summary?.total ?? data.cards?.length ?? 0} note="Eq. 1 through Eq. 7" />
        <MetricCard label="Passing" value={data.summary?.passed ?? data.cards?.filter((c) => c.verdict === "PASS").length ?? 0} tone="sage" />
        <MetricCard label="Failing" value={data.summary?.failed ?? data.cards?.filter((c) => c.verdict === "FAIL").length ?? 0} tone="danger" />
        <MetricCard label="Outcome" value={allPass ? "ALL PASS" : "FAIL"} tone={allPass ? "sage" : "danger"} />
      </div>

      <Card title="Scope and guarantees">
        <p className="text-sm text-ink-soft">
          The demo calls the <span className="font-semibold">existing production equation functions</span> and compares their
          outputs against <span className="font-semibold">independently recomputed expected values</span>. It changes nothing:
          no CASE-001 decisions, no grades, no verification flags, no analyses, no credit approvals, no research formulas and
          no thresholds.
        </p>
        <div className="flex flex-wrap gap-2 mt-3">
          {data.changes_nothing.map((c) => (<Badge key={c} tone="neutral">{c}</Badge>))}
        </div>
        <p className="text-[11px] text-ink-faint mt-3">Read-only: db_writes = {String(data.db_writes)}, read_only = {String(data.read_only)}</p>
      </Card>

      <div className="mt-6 space-y-4">
        {(data.cards ?? []).map((c) => (<CardPanel key={c.equation_id} card={c} />))}
      </div>

      <div className="mt-6">
        <Button onClick={() => window.location.reload()}>Reload verification payload</Button>
      </div>

      <div className="mt-8">
        <InfoNote message="Illustrative / simulated inputs are used where real evidence is not available; they are never presented as authentic student data." />
      </div>
    </div>
  );
}
