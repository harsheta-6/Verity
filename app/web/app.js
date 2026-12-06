"use strict";
const $ = (id) => document.getElementById(id);
const state = {
  config: null,
  jobId: null,
  data: null,
  attemptId: null,
  pinnedAttempt: false,
  source: null,
  events: new Map(),
  refreshing: false,
  refreshAgain: false,
  decision: null,
};
function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined && value !== null) node.textContent = String(value);
  if (className) node.className = className;
  return node;
}
function button(label, handler, className = "secondary") {
  const node = el("button", label, className);
  node.type = "button";
  node.addEventListener("click", handler);
  return node;
}
function link(label, href) {
  const node = el("a", label);
  node.href = href;
  node.target = "_blank";
  node.rel = "noopener";
  return node;
}
function error(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}
function scalar(value) {
  return value === null ? "NULL" : String(value);
}
async function api(path, options = {}) {
  const headers = { ...options.headers };
  if (options.body) {
    headers["Content-Type"] = "application/json";
    headers["X-Verity-Token"] = state.config.csrf_token;
  }
  const response = await fetch(path, { ...options, headers });
  const data = await response.json();
  if (!response.ok)
    throw new Error(
      data.message || data.detail || `Request failed (${response.status})`,
    );
  return data;
}
function changeMode() {
  const fixture = $("mode").value === "fixture";
  $("question").readOnly = fixture;
  $("dataset").disabled = fixture;
  if (fixture) {
    $("question").value = state.config.fixture_question;
    $("dataset").value = "synthetic_ecommerce";
  } else $("question").value = "";
  $("mode-note").textContent = fixture
    ? "Fixed scripted scenario using real PostgreSQL. It does not measure live model reasoning."
    : "Uses your locally configured model and independent judge. SQL remains restricted to read-only analysis.";
}
async function loadHistory() {
  const jobs = await api("/api/runs");
  $("history-list").replaceChildren();
  if (!jobs.length)
    $("history-list").append(el("p", "No saved analyses yet.", "small muted"));
  jobs.forEach((job) => {
    const node = button(
      job.request.mode === "fixture"
        ? "West revenue · scripted demo"
        : job.request.question,
      () => selectJob(job.id).catch((exc) => error(exc.message)),
      "history-item",
    );
    node.append(
      el(
        "span",
        `${job.status} · ${new Date(job.created_at).toLocaleString()}`,
      ),
    );
    $("history-list").append(node);
  });
}
async function selectJob(id) {
  if (state.source) state.source.close();
  state.jobId = id;
  state.attemptId = null;
  state.pinnedAttempt = false;
  state.data = null;
  state.events.clear();
  window.history.replaceState(null, "", `/?run=${encodeURIComponent(id)}`);
  error("");
  $("progress-list").replaceChildren();
  await refresh();
  const selected = id;
  const source = new EventSource(`/api/runs/${id}/events`);
  state.source = source;
  $("stream-status").textContent = "Connected to saved progress";
  source.addEventListener("progress", (event) => {
    if (state.jobId !== selected) return;
    const item = JSON.parse(event.data);
    state.events.set(item.sequence, item);
    $("progress-list").replaceChildren(
      ...[...state.events.values()].map((item) => el("li", item.message)),
    );
    $("progress-list").scrollTop = $("progress-list").scrollHeight;
    refresh().catch((exc) => error(exc.message));
  });
  source.addEventListener("end", () => {
    source.close();
    $("stream-status").textContent = "Saved progress complete";
    refresh()
      .then(loadHistory)
      .catch((exc) => error(exc.message));
  });
  source.onerror = () => {
    if (source.readyState !== EventSource.CLOSED)
      $("stream-status").textContent = "Reconnecting to saved progress…";
  };
}
async function refresh() {
  if (state.refreshing) {
    state.refreshAgain = true;
    return;
  }
  state.refreshing = true;
  try {
    do {
      state.refreshAgain = false;
      const id = state.jobId;
      const data = await api(`/api/runs/${id}`);
      if (id !== state.jobId) {
        state.refreshAgain = true;
        continue;
      }
      state.data = data;
      render();
    } while (state.refreshAgain);
  } finally {
    state.refreshing = false;
  }
}
function attempt() {
  return state.data?.history?.attempts.find(
    (item) => item.analysis.run.id === state.attemptId,
  );
}
function render() {
  const data = state.data,
    attempts = data.history?.attempts || [];
  const selected = state.pinnedAttempt ? state.attemptId : null;
  $("attempt").replaceChildren(
    ...attempts.map((item) => {
      const option = el(
        "option",
        `Attempt ${item.index + 1} · ${item.analysis.verification_status.replaceAll("_", " ")}`,
      );
      option.value = item.analysis.run.id;
      return option;
    }),
  );
  state.attemptId = attempts.some((item) => item.analysis.run.id === selected)
    ? selected
    : attempts.at(-1)?.analysis.run.id;
  if (state.attemptId) $("attempt").value = state.attemptId;
  $("attempt").disabled = !attempts.length;
  $("run-title").textContent =
    data.job.request.mode === "fixture"
      ? "West revenue: from doubt to evidence"
      : "Verified analysis";
  $("job-status").textContent = data.history
    ? `${data.job.status === "failed" ? "Job failed · " : ""}Session ${data.history.session.status}`
    : data.job.status;
  $("run-meta").textContent =
    `${data.job.request.mode === "fixture" ? "SCRIPTED FIXTURE · live reasoning untested" : "LIVE MODEL"} · ${data.history?.session.question || "Starting analysis"}`;
  if (data.job.error) error(data.job.error);
  const current = attempt();
  $("claims").replaceChildren();
  $("claim-counts").replaceChildren();
  if (current) {
    const analysis = current.analysis;
    for (const status of ["supported", "contradicted", "unverifiable"])
      $("claim-counts").append(
        el(
          "span",
          `${analysis.verdicts.filter((item) => item.status === status).length} ${status}`,
          `badge ${status}`,
        ),
      );
    if (!analysis.verdicts.length)
      $("claims").append(
        el(
          "div",
          analysis.error ||
            "This attempt is running. Claims will appear after verification.",
          "empty",
        ),
      );
    analysis.claims.forEach((claim) => {
      const verdict = analysis.verdicts.find(
        (item) => item.claim_id === claim.id,
      );
      if (!verdict) return;
      const card = el("article", null, `claim-card is-${verdict.status}`);
      card.dataset.claimId = claim.id;
      card.dataset.status = verdict.status;
      const badges = el("div", null, "badge-row");
      badges.append(
        el("span", verdict.status, `badge ${verdict.status}`),
        el("span", `Tier ${verdict.tier} · ${claim.type}`, "small muted"),
      );
      const statement = el("p", null, "claim-text");
      statement.append(
        el(verdict.status === "contradicted" ? "del" : "span", claim.text),
      );
      card.append(
        badges,
        statement,
        el(
          "p",
          `${verdict.status === "unverifiable" ? "Cannot verify: " : ""}${verdict.reason}`,
          "reason",
        ),
        button("Open evidence ↗", () =>
          showEvidence(analysis.run.id, claim.id).catch((exc) =>
            error(exc.message),
          ),
        ),
      );
      $("claims").append(card);
    });
  }
  const final = attempts.at(-1);
  $("draft-high").disabled =
    data.job.status !== "completed" ||
    data.history?.session.status !== "succeeded" ||
    (!state.config.local_only && data.job.request.mode === "live") ||
    data.actions.some(
      (item) =>
        item.request.kind === "ticket" &&
        item.request.target === "finance_review",
    ) ||
    !final;
  renderActions();
  renderReport();
}
function renderActions() {
  const actions = state.data.actions;
  $("action-count").textContent = actions.length;
  $("actions").replaceChildren();
  if (!actions.length)
    $("actions").append(
      el(
        "div",
        "No actions have been proposed. An unchecked finding cannot be released.",
        "empty",
      ),
    );
  actions.forEach((record) => {
    const action = record.action,
      card = el("article", null, "action-card");
    card.dataset.actionId = action.id;
    card.dataset.outboxState = record.outbox.state;
    const row = el("div", null, "badge-row");
    row.append(
      el(
        "span",
        record.outbox.state.replaceAll("_", " "),
        `badge ${["blocked", "rejected"].includes(record.outbox.state) ? "contradicted" : record.outbox.state === "awaiting_approval" ? "unverifiable" : "supported"}`,
      ),
      el("span", ` · ${action.risk_tier} risk · ${action.kind}`, "small muted"),
    );
    card.append(
      row,
      el("h4", action.payload.title || "Action blocked before drafting"),
      el(
        "p",
        `Destination: ${record.request.target} · simulated only · version ${record.outbox.version}`,
        "small muted",
      ),
    );
    if (action.payload.body) card.append(el("pre", action.payload.body));
    if (action.gate_reasons.length) {
      const reasons = el("ul");
      action.gate_reasons.forEach((reason) =>
        reasons.append(el("li", gateReason(reason))),
      );
      card.append(reasons);
    }
    if (record.request.supersedes_action_id)
      card.append(
        el(
          "p",
          `Supersedes blocked action ${record.request.supersedes_action_id}`,
          "small muted",
        ),
      );
    const controls = el("div", null, "button-row");
    if (record.outbox.state === "awaiting_approval")
      controls.append(
        button("Approve", () => decide(record, "approve"), "primary"),
        button("Reject", () => decide(record, "reject")),
      );
    if (record.outbox.state === "ready")
      controls.append(
        button("Simulate delivery", () => decide(record, "simulate")),
      );
    card.append(controls);
    const details = el("details");
    details.append(el("summary", "Gate, adversarial check & audit history"));
    details.append(
      el(
        "pre",
        JSON.stringify(
          {
            gate: action.gate_result,
            gate_reasons: action.gate_reasons,
            approval: action.approval_state,
            adversarial: record.adversarial,
            events: record.events,
          },
          null,
          2,
        ),
      ),
    );
    card.append(details);
    $("actions").append(card);
  });
}
function gateReason(reason) {
  const [code, claimId] = reason.split(":");
  const claim = state.data.history?.attempts
    .flatMap((item) => item.analysis.claims)
    .find((item) => item.id === claimId);
  const messages = {
    claim_contradicted: "Contradicted claim",
    claim_unverifiable: "Unverifiable claim",
    causal_claim: "SQL cannot establish this cause",
    missing_or_foreign_claim: "A selected claim is unavailable for this run",
    claim_evidence_unavailable:
      "Saved evidence is missing, failed, or incomplete",
    claim_citation_invalid: "A claim has an invalid evidence citation",
    analysis_not_verified: "The analysis has not passed claim verification",
    review_incomplete: "The claim review is incomplete",
    retry_attempt_not_final_success:
      "This is not the successfully verified final retry attempt",
    independent_rederivation_not_agreed:
      "The independent query has not agreed with the analysis",
    adversarial_clearance_missing:
      "The adversarial pass has not cleared this action",
    adversarial_evidence_mismatch:
      "The adversarial check refers to different evidence",
    adversarial_claim_coverage_invalid:
      "The adversarial check did not cover the required claims",
    adversarial_citation_invalid:
      "The adversarial check has an invalid citation",
    draft_not_completed: "Drafting is blocked until the evidence gate passes",
    drafter_unavailable: "The action drafter is not configured",
    draft_failed: "The action could not be drafted",
    unsafe_followup_sql: "The follow-up query failed the read-only SQL policy",
  };
  return `${messages[code] || code.replaceAll("_", " ")}${claim ? `: ${claim.text}` : ""}`;
}
function renderReport() {
  const current = attempt(),
    area = $("report-content");
  area.replaceChildren();
  const report = current && state.data.reports[current.analysis.run.id];
  if (!report) {
    area.className = "empty";
    area.textContent =
      "A stable report becomes available after claim verification.";
    return;
  }
  area.className = "report-card";
  area.append(
    el("div", "SAVED LEDGER SNAPSHOT", "eyebrow"),
    el("h3", `Report for attempt ${current.index + 1}`),
    el(
      "p",
      "Each claim links to its SQL, saved rows, and verifier notes. Contradicted claims stay visible with corrections; uncertainty stays explicit.",
      "muted",
    ),
    link("Open evidence-linked report ↗", report.path),
    el("p", `Stable path: ${report.path}`, "small muted"),
  );
}
function table(query, claim) {
  const wrap = el("div", null, "table-wrap"),
    node = el("table"),
    head = el("thead"),
    body = el("tbody"),
    labels = el("tr");
  labels.append(el("th", "Row"));
  query.result_columns.forEach((column) => labels.append(el("th", column)));
  head.append(labels);
  query.result_rows.forEach((row, index) => {
    const tr = el("tr");
    tr.append(el("th", index + 1));
    row.forEach((cell, col) => {
      const td = el("td", scalar(cell));
      if (
        claim.linked_query === query.id &&
        claim.referenced_cells.some(
          (ref) => ref.row_index === index && ref.column_index === col,
        )
      )
        td.className = "cited";
      tr.append(td);
    });
    body.append(tr);
  });
  node.append(head, body);
  wrap.append(node);
  return wrap;
}
async function showEvidence(runId, claimId) {
  $("evidence-content").textContent = "Loading saved evidence…";
  $("evidence-dialog").showModal();
  try {
    const data = await api(`/api/analyses/${runId}/claims/${claimId}`),
      area = $("evidence-content");
    area.replaceChildren();
    area.append(
      el("span", data.verdict.status, `badge ${data.verdict.status}`),
      el("p", data.claim.text, "claim-text"),
      el("p", data.verdict.reason, "muted"),
    );
    const report = state.data.reports[runId];
    if (report)
      area.append(
        link("Open stable evidence page ↗", `${report.path}/claims/${claimId}`),
      );
    data.queries.forEach((query) => {
      const details = el("details");
      details.open = query.role === "primary";
      details.append(
        el("summary", `${query.role} SQL · ${query.row_count} observed rows`),
        el("pre", query.sql),
      );
      if (query.executed_sql)
        details.append(el("h3", "Executed SQL"), el("pre", query.executed_sql));
      if (query.error || query.truncated)
        details.append(
          el(
            "p",
            query.error || "Truncated result; only saved rows are shown.",
            "error",
          ),
        );
      if (!query.result_rows.length)
        details.append(el("p", "No saved rows.", "muted"));
      else details.append(table(query, data.claim));
      area.append(details);
    });
    const route = data.review.routes.find((item) => item.claim_id === claimId);
    area.append(
      el("h3", "Verifier notes"),
      el(
        "pre",
        JSON.stringify(
          {
            assessment: data.review.assessment,
            route,
            citations: data.verdict.evidence_refs,
          },
          null,
          2,
        ),
      ),
    );
  } catch (exc) {
    $("evidence-content").textContent = exc.message;
  }
}
function decide(record, operation) {
  state.decision = {
    id: record.action.id,
    operation,
    version: record.outbox.version,
  };
  $("decision-title").textContent =
    `${operation[0].toUpperCase() + operation.slice(1)} action`;
  $("decision-context").textContent =
    `${record.action.risk_tier} risk · ${record.request.target} · version ${record.outbox.version}`;
  $("reason").value = "";
  $("decision-error").hidden = true;
  $("confirm-decision").disabled = false;
  $("decision-dialog").showModal();
}
async function benchmark() {
  const data = await api("/api/benchmarks"),
    area = $("benchmark-content");
  area.replaceChildren();
  area.append(
    el(
      "p",
      `Saved ${new Date(data.checked_at).toLocaleString()} · scripted re-derivation and judge fixtures · live accuracy unmeasured`,
      "small muted",
    ),
  );
  const metrics = el("div", null, "benchmark-metrics");
  [
    [data.metrics.static.catch_rate_percent, "Model-free fault catch rate"],
    [
      data.metrics_with_equivalent_controls.static.false_positive_rate_percent,
      "Model-free alerts on all correct outcomes",
    ],
    [
      data.metrics.combined.catch_rate_percent,
      "Catch rate with known-correct SQL fixtures",
    ],
  ].forEach(([value, label]) => {
    const card = el("div", null, "metric");
    card.append(el("strong", `${value.toFixed(2)}%`), el("span", label));
    metrics.append(card);
  });
  area.append(metrics);
  area.append(
    el(
      "p",
      `${data.valid_faulty_cases} answer-changing faults · ${data.reference_questions} clean controls · ${data.equivalent_mutations_excluded_from_rates} unchanged-result mutations excluded from fault rates. Known-correct re-derivation fixtures test comparison behavior, not live reasoning quality.`,
      "small muted",
    ),
  );
  function metricTable(headers, rows) {
    const wrap = el("div", null, "table-wrap"),
      table = el("table"),
      head = el("thead"),
      body = el("tbody"),
      tr = el("tr");
    headers.forEach((label) => tr.append(el("th", label)));
    head.append(tr);
    rows.forEach((values) => {
      const row = el("tr");
      values.forEach((value) => row.append(el("td", value)));
      body.append(row);
    });
    table.append(head, body);
    wrap.append(table);
    return wrap;
  }
  area.append(
    el("h3", "Component contribution"),
    metricTable(
      ["Check", "Faults caught", "Catch rate", "Clean-control alerts"],
      [
        "lint",
        "sanity",
        "question_contract",
        "static",
        "rederivation_comparator",
        "combined",
      ].map((key) => {
        const item = data.metrics[key];
        return [
          key.replaceAll("_", " "),
          `${item.true_positives}/${item.faulty_cases}`,
          `${item.catch_rate_percent}%`,
          `${item.false_positives}/${item.correct_controls}`,
        ];
      }),
    ),
  );
  area.append(
    el("h3", "Mutation families"),
    metricTable(
      ["Mutation", "Model-free catch rate", "With SQL fixtures"],
      Object.entries(data.per_mutation_type).map(([name, values]) => [
        name.replaceAll("_", " "),
        `${values.static.catch_rate_percent}%`,
        `${values.combined.catch_rate_percent}%`,
      ]),
    ),
  );
  area.append(
    el("h3", "Later tiers"),
    el(
      "p",
      `Tier 2 adds ${data.per_tier.tier_2.additional_risk_flags} statistical risk flags in controlled cases. Tier 3 adds ${data.per_tier.tier_3.fixture_semantic_supports_added} supports and ${data.per_tier.tier_3.fixture_semantic_contradictions_added} contradictions in scripted semantic cases. These are separate from SQL fault catches; later tiers add zero SQL catches on this corpus.`,
      "small muted",
    ),
    el(
      "p",
      `Source: ${data.source} · SHA-256 ${data.source_sha256}`,
      "small muted",
    ),
  );
}
$("mode").addEventListener("change", changeMode);
$("attempt").addEventListener("change", () => {
  state.attemptId = $("attempt").value;
  state.pinnedAttempt = true;
  render();
});
document.querySelectorAll("[data-view]").forEach((tab) =>
  tab.addEventListener("click", () => {
    document.querySelectorAll("[data-view]").forEach((item) => {
      item.classList.toggle("active", item === tab);
      item.setAttribute("aria-pressed", String(item === tab));
    });
    document.querySelectorAll(".view").forEach((view) => {
      view.hidden = view.id !== `view-${tab.dataset.view}`;
    });
  }),
);
$("run-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("start-run").disabled = true;
  error("");
  try {
    const mode = $("mode").value,
      payload = {
        mode,
        dataset: $("dataset").value,
        draft_alert: $("draft-alert").checked,
      };
    if (mode === "live") payload.question = $("question").value;
    const job = await api("/api/runs", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    await selectJob(job.id);
    await loadHistory();
  } catch (exc) {
    error(exc.message);
  } finally {
    $("start-run").disabled = false;
  }
});
$("refresh-history").addEventListener("click", () =>
  loadHistory().catch((exc) => error(exc.message)),
);
$("close-evidence").addEventListener("click", () =>
  $("evidence-dialog").close(),
);
$("cancel-decision").addEventListener("click", () =>
  $("decision-dialog").close(),
);
$("decision-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("confirm-decision").disabled = true;
  try {
    const decision = state.decision;
    await api(`/api/actions/${decision.id}/${decision.operation}`, {
      method: "POST",
      body: JSON.stringify({
        expected_version: decision.version,
        actor: $("actor").value,
        reason: $("reason").value,
      }),
    });
    $("decision-dialog").close();
    await refresh();
  } catch (exc) {
    $("decision-error").textContent = exc.message;
    $("decision-error").hidden = false;
    await refresh();
  } finally {
    $("confirm-decision").disabled = false;
  }
});
$("draft-high").addEventListener("click", async () => {
  $("draft-high").disabled = true;
  error("");
  try {
    const final = state.data.history.attempts.at(-1).analysis;
    await api(`/api/analyses/${final.run.id}/actions`, {
      method: "POST",
      body: JSON.stringify({
        kind: "ticket",
        target: "finance_review",
        evidence_claim_ids: final.claims.map((claim) => claim.id),
      }),
    });
    await refresh();
  } catch (exc) {
    error(exc.message);
    $("draft-high").disabled = false;
  }
});
async function init() {
  try {
    state.config = await api("/api/config");
    $("workspace-mode").textContent = state.config.local_only
      ? "LOCAL WORKSPACE"
      : "OPERATOR WORKSPACE";
    if (state.config.demo_job_id) {
      $("open-demo").hidden = false;
      $("open-demo").addEventListener("click", () =>
        selectJob(state.config.demo_job_id).catch((exc) => error(exc.message)),
      );
    }
    state.config.datasets.forEach((item) => {
      const option = el("option", item.id.replaceAll("_", " "));
      option.value = item.id;
      $("dataset").append(option);
    });
    $("mode").querySelector('[value="live"]').disabled =
      !state.config.live_available;
    changeMode();
    $("start-run").disabled = false;
    await Promise.all([loadHistory(), benchmark()]);
    const id = new URLSearchParams(location.search).get("run");
    if (id) await selectJob(id);
  } catch (exc) {
    error(exc.message);
  }
}
init();
