const INTENT_LABELS = {
  auth: "Verification",
  order: "Order Care",
  complaint: "Complaint",
  refund: "Refund",
};

export default function SupportContextStrip({ context }) {
  if (!context) return null;

  const items = [];

  if (context.customerName) {
    items.push({
      key: "customer",
      label: "Customer",
      value: context.customerMobileMasked
        ? `${context.customerName} (${context.customerMobileMasked})`
        : context.customerName,
    });
  }

  if (context.orderId) {
    items.push({
      key: "order",
      label: "Order",
      value: context.orderStatus ? `${context.orderId} · ${context.orderStatus}` : context.orderId,
    });
  }

  if (context.ticketId) {
    items.push({
      key: "ticket",
      label: "Ticket",
      value: context.ticketId,
    });
  }

  if (context.refundId) {
    items.push({
      key: "refund",
      label: "Refund",
      value: context.refundStatus ? `${context.refundId} · ${context.refundStatus}` : context.refundId,
    });
  }

  if (context.activeIntent && INTENT_LABELS[context.activeIntent]) {
    items.push({
      key: "intent",
      label: "Topic",
      value: INTENT_LABELS[context.activeIntent],
    });
  }

  if (items.length === 0) return null;

  return (
    <div className="vc-context-strip" aria-label="Active support details">
      {items.map((item) => (
        <div key={item.key} className="vc-context-pill">
          <span className="vc-context-label">{item.label}</span>
          <span className="vc-context-value">{item.value}</span>
        </div>
      ))}
    </div>
  );
}
