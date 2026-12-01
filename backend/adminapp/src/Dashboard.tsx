import { useCallback, useEffect, useState } from "react";
import { api, Analytics, ORDER_STATUS_LABELS, OrderStatus, ReceiptVerification } from "./api";

const money = new Intl.NumberFormat("en-KE", { style: "currency", currency: "KES" });
const date = new Intl.DateTimeFormat("en-KE", { timeZone: "Africa/Nairobi", day: "numeric", month: "short" });
const paymentMethods: Record<string, string> = {
  mpesa: "M-Pesa", paypal: "PayPal", pesapal: "Pesapal", card: "Card",
};

function EyeIcon({ off }: { off: boolean }) {
  return off ? (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M17.9 17.9A10.4 10.4 0 0 1 12 20C6 20 2 12 2 12a18.5 18.5 0 0 1 5.1-5.9M9.9 4.2A10 10 0 0 1 12 4c6 0 10 8 10 8a18.6 18.6 0 0 1-2.2 3.2M2 2l20 20M9.9 9.9a3 3 0 0 0 4.2 4.2" />
    </svg>
  ) : (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2 12s3.6-8 10-8 10 8 10 8-3.6 8-10 8-10-8-10-8Z" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  );
}

/** Presentation-only privacy toggle. Server-side authorization is unaffected. */
function AmountToggle({ hidden, onToggle }: { hidden: boolean; onToggle: () => void }) {
  const label = hidden ? "Show sales amounts" : "Hide sales amounts";
  return (
    <button type="button" className="amount-toggle" onClick={onToggle} aria-pressed={hidden} aria-label={label} title={label}>
      <EyeIcon off={!hidden} />
    </button>
  );
}

function VerificationChecklist() {
  return (
    <div className="verify-checklist">
      <h4>What to compare</h4>
      <ul>
        <li>
          <strong>Customer</strong> â€” the name, phone and email must belong to the person in front of
          you. A genuine QR code or PDF can be copied onto a fake receipt and handed to someone else.
        </li>
        <li>
          <strong>Receipt number and amount</strong> â€” both must match the document exactly.
        </li>
        <li>
          <strong>Fingerprint</strong> â€” the 16-character code printed on the receipt must be
          identical.
        </li>
        <li>
          <strong>Issued</strong> â€” a recent date and time, in East Africa time (EAT).
        </li>
        <li>
          <strong>Order status</strong> â€” must be a paid status. <em>Refunded</em> or{" "}
          <em>requires review</em> means stop and escalate to a finance administrator.
        </li>
      </ul>
      <p className="verify-checklist-note">
        <strong>A verified receipt is proof of payment only</strong> â€” not proof of the claim and not
        authority to collect goods. Release an order only against the customerâ€™s separate single-use
        pickup code. If anything above does not match, do not release the order.
      </p>
    </div>
  );
}

function ReceiptVerificationPanel() {
  const [code, setCode] = useState("");
  const [result, setResult] = useState<ReceiptVerification | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const verify = useCallback(async (value: string) => {
    setBusy(true);
    setError("");
    setResult(null);
    try {
      setResult(await api.verifyReceipt(value));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Verification failed. Please retry.");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    // Receipt QR codes open this dashboard with the token in the URL fragment.
    const match = window.location.hash.match(/^#verify\/([A-Za-z0-9_-]{43})$/);
    if (match) {
      setCode(match[1]);
      void verify(match[1]);
    }
  }, [verify]);

  return (
    <section className="panel" id="receipt-verification" aria-labelledby="receipt-verify-title">
      <div className="section-heading">
        <h3 id="receipt-verify-title">Verify a receipt</h3>
      </div>
      <p>Check a receipt against the authoritative payment record. Verification is staff-only.</p>
      <VerificationChecklist />
      <form className="verify-form" onSubmit={(event) => {
        event.preventDefault();
        void verify(code.trim());
      }}>
        <label htmlFor="receipt-verification-code">Verification code</label>
        <input
          id="receipt-verification-code"
          value={code}
          onChange={(event) => setCode(event.target.value)}
          maxLength={43}
          autoComplete="off"
          required
        />
        <button type="submit" className="btn" disabled={busy || !code.trim()}>
          {busy ? "Checkingâ€¦" : "Verify receipt"}
        </button>
      </form>
      {error && <div role="alert" className="error">{error}</div>}
      {result && (
        <div role="status" className="verification-result">
          <p><strong>{result.verified ? "Verified payment" : result.detail || "Not verified"}</strong></p>
          {result.verified && (
            <dl>
              <dt>Receipt</dt><dd>{result.receipt_number}</dd>
              <dt>Order</dt><dd>{result.order_number}</dd>
              <dt>Amount</dt><dd>{money.format(Number(result.amount))}</dd>
              <dt>Issued</dt><dd>{result.issued ? new Date(result.issued).toLocaleString("en-KE", { timeZone: "Africa/Nairobi" }) : "â€”"}</dd>
              <dt>Fingerprint</dt><dd>{result.fingerprint}</dd>
              <dt>Customer</dt><dd>{[result.customer_name, result.customer_phone, result.customer_email].filter(Boolean).join(" Â· ")}</dd>
              <dt>Payment</dt><dd>{result.payment_method} {result.provider_reference ? `Â· ${result.provider_reference}` : ""}</dd>
              <dt>Order status</dt><dd>{result.order_status} {result.collection_status ? `Â· ${result.collection_status}` : ""}</dd>
            </dl>
          )}
        </div>
      )}
    </section>
  );
}

export function Dashboard() {
  const [data, setData] = useState<Analytics | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [period, setPeriod] = useState("30");
  const [hideAmounts, setHideAmounts] = useState(() => {
    try { return localStorage.getItem("manager_hide_overview_amounts") === "true"; }
    catch { return false; }
  });

  function toggleAmounts() {
    const next = !hideAmounts;
    setHideAmounts(next);
    try { localStorage.setItem("manager_hide_overview_amounts", String(next)); }
    catch { /* The setting remains active until this page is closed. */ }
  }

  function displayAmount(value: string) {
    return hideAmounts ? "KES \u2022\u2022\u2022\u2022" : money.format(Number(value));
  }

  useEffect(() => {
    let alive = true;
    api.analytics(period)
      .then(value => { if (alive) setData(value); })
      .catch(error => { if (alive) setError(error.message); });
    return () => { alive = false; };
  }, [attempt, period]);

  return (
    <>
      <div className="dashboard-heading">
        <h2>Store overview</h2>
        <nav aria-label="Common tasks" className="dashboard-actions">
          <a className="btn" href="#products/new">Add a product</a>
          <a className="btn ghost" href="#orders">Manage orders</a>
          <a className="btn ghost" href="#receipt-verification">Verify a receipt</a>
          <a className="btn ghost" href="#settings">Change homepage photo</a>
        </nav>
      </div>

      <div className="dashboard-kpis">
        {data && (
          <>
            <div className="kpi">
              <div className="kpi-head">
                <span className="kpi-label">Gross sales</span>
                <AmountToggle hidden={hideAmounts} onToggle={toggleAmounts} />
              </div>
              <strong className={hideAmounts ? "kpi-value amount-masked" : "kpi-value"}>{displayAmount(data.payments?.received ?? "0")}</strong>
            </div>
            <div className="kpi">
              <span className="kpi-label">Total orders</span>
              <strong className="kpi-value">{data.total_orders}</strong>
            </div>
            <div className="kpi">
              <span className="kpi-label">Paid orders</span>
              <strong className="kpi-value">{data.payments?.to_dispatch ?? "—"}</strong>
            </div>
            <div className="kpi">
              <span className="kpi-label">Pending payments</span>
              <strong className="kpi-value">{data.payments?.awaiting_payment ?? "—"}</strong>
            </div>
            <div className="kpi">
              <span className="kpi-label">Low stock</span>
              <strong className="kpi-value">{data.low_stock.length}</strong>
            </div>
            <div className="kpi">
              <span className="kpi-label">Customers</span>
              <strong className="kpi-value">{data.total_users}</strong>
            </div>
          </>
        )}
      </div>

      {data && data.monthly && data.monthly.length > 0 && (
        <section className="panel" aria-labelledby="revenue-chart-title">
          <div className="section-heading">
            <h3 id="revenue-chart-title">Sales over time</h3>
          </div>
          <div className="chart-container">
            <svg viewBox="0 0 600 200" className="revenue-chart" aria-label="Revenue chart">
              {data.monthly.map((m, i) => {
                const max = Math.max(...data.monthly.map(x => x.revenue));
                const height = max > 0 ? (m.revenue / max) * 160 : 0;
                const x = 20 + i * (560 / data.monthly.length);
                const y = 180 - height;
                return (
                  <g key={i}>
                    <rect x={x} y={y} width={Math.max(560 / data.monthly.length - 4, 2)} height={height} fill="var(--accent)" rx="2" />
                    <text x={x + (560 / data.monthly.length - 4) / 2} y={195} fontSize="10" textAnchor="middle" fill="var(--muted)">{m.month ? m.month.split("-")[1] + "/" + m.month.split("-")[0].slice(2) : "?"}</text>
                  </g>
                );
              })}
            </svg>
          </div>
        </section>
      )}

      <div className="dashboard-work">
        <section className="panel sales-panel" aria-labelledby="sales-title">
          <div className="section-heading">
            <h3 id="sales-title">Payments received</h3>
            <AmountToggle hidden={hideAmounts} onToggle={toggleAmounts} />
            <label className="sales-period">
              <span>Period</span>
              <select value={period} onChange={(event) => {
                setData(null);
                setError("");
                setPeriod(event.target.value);
              }}>
                <option value="7">Last 7 days</option>
                <option value="30">Last 30 days</option>
                <option value="90">Last 90 days</option>
                <option value="all">All time</option>
              </select>
            </label>
          </div>
          {error ? (
            <div role="alert" className="error">
              {error} <button className="btn ghost" onClick={() => { setError(""); setAttempt(value => value + 1); }}>Retry</button>
            </div>
          ) : !data ? (
            <div role="status" aria-label="Loading payments">
              <div className="skeleton skeleton-number" />
              <div className="skeleton skeleton-text" />
              <div className="skeleton skeleton-row" />
              <div className="skeleton skeleton-row" />
            </div>
          ) : !data.payments ? (
            <p>Payment details are unavailable.</p>
          ) : (
            <>
              <p className={hideAmounts ? "sales-total is-masked" : "sales-total"}>{displayAmount(data.payments?.received ?? "0")}</p>
              <p className="sales-note">Gross online payments recorded by the shop, before refunds and fees.</p>
              {data.payments?.by_method?.length > 0 && (
                <ul className="dashboard-list">
                  {data.payments.by_method.map(row => (
                    <li key={row.method}>
                      <span>{paymentMethods[row.method] || row.method}<small>{row.count} {row.count === 1 ? "payment" : "payments"}</small></span>
                      <strong>{displayAmount(row.amount)}</strong>
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </section>

        {data?.payments && (
          <section className="panel dispatch-panel" aria-labelledby="orders-to-check">
            <div className="section-heading">
              <h3 id="orders-to-check">Orders to check</h3>
              <a href="#orders">View orders</a>
            </div>
            <ul className="dashboard-list">
              <li><span>Ready to prepare or send</span><strong>{data.payments?.to_dispatch ?? 0}</strong></li>
              <li><span>Awaiting payment</span><strong>{data.payments.awaiting_payment}</strong></li>
            </ul>
          </section>
        )}
      </div>

      {data && (
        <div className="cols dashboard-columns">
          <section className="panel" aria-labelledby="recent-orders-title">
            <div className="section-heading">
              <h3 id="recent-orders-title">Recent orders</h3>
              <a href="#orders">View orders</a>
            </div>
            {data.recent_orders.length ? (
              <ul className="dashboard-list">
                {data.recent_orders.map(order => (
                  <li key={order.id}>
                    <span><strong>{order.order_number}</strong><small>{order.customer_name} Â· {date.format(new Date(order.created_at))}</small></span>
                    <span><span className={hideAmounts ? "amount-masked" : undefined}>{displayAmount(order.total)}</span><small>{ORDER_STATUS_LABELS[order.status as OrderStatus] ?? order.status}</small></span>
                  </li>
                ))}
              </ul>
            ) : <p>No orders yet.</p>}
          </section>
          <section className="panel" aria-labelledby="low-stock-title">
            <div className="section-heading">
              <h3 id="low-stock-title">Low stock</h3>
              <a href="#products">View products</a>
            </div>
            {data.low_stock.length ? (
              <ul className="dashboard-list">
                {data.low_stock.slice(0, 8).map((stock, index) => (
                  <li key={index}>
                    <span>
                      <a href={`/products/${stock.slug}/`} target="_blank" rel="noopener noreferrer" className="low-stock-link">{stock.product}</a>
                    </span>
                    <strong className={stock.available <= 2 ? "text-danger" : ""}>{stock.available} left</strong>
                  </li>
                ))}
              </ul>
            ) : (
              <div className="empty-state">
                <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><circle cx="7" cy="7" r="1.5"/></svg>
                <p>All products are well stocked.</p>
              </div>
            )}
          </section>
        </div>
      )}
      <ReceiptVerificationPanel />
    </>
  );
}
