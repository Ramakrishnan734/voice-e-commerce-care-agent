/**
 * Pure helpers to extract genuine backend context and classify dialogue entries
 * from `VoiceTurnResponse` without ever fabricating fields.
 */

export const INITIAL_SUPPORT_CONTEXT = {
  customerName: null,
  customerMobileMasked: null,
  orderId: null,
  orderStatus: null,
  ticketId: null,
  refundId: null,
  refundStatus: null,
  activeIntent: null,
};

export function extractSupportContext(prev = INITIAL_SUPPORT_CONTEXT, turn = {}) {
  const sd = turn?.structured_data && typeof turn.structured_data === "object" ? turn.structured_data : {};
  const intent = turn?.intent || null;
  const agent = turn?.agent || null;

  const isOrderTurn = intent === "order" || agent === "order_agent";
  const isRefundTurn = intent === "refund" || agent === "refund_agent";

  return {
    customerName: sd.customer_name || prev.customerName,
    customerMobileMasked: sd.mobile_number_masked || prev.customerMobileMasked,
    orderId: sd.order_id || prev.orderId,
    orderStatus: isOrderTurn ? sd.status || sd.current_status || prev.orderStatus : prev.orderStatus,
    ticketId: sd.ticket_id || prev.ticketId,
    refundId: sd.refund_id || prev.refundId,
    refundStatus: isRefundTurn
      ? sd.status || sd.current_status || prev.refundStatus
      : sd.refund_status || prev.refundStatus,
    activeIntent:
      intent && !["clarify", "out_of_scope", "goodbye"].includes(intent) ? intent : prev.activeIntent,
  };
}

export function classifyMessageCategory(turn = {}) {
  const { status, agent, intent } = turn;

  if (
    status === "requires_auth" ||
    status === "otp_required" ||
    agent === "auth_agent" ||
    intent === "auth"
  ) {
    return { key: "auth", label: "Verification" };
  }
  if (intent === "order" || agent === "order_agent") {
    return { key: "order", label: "Order" };
  }
  if (intent === "complaint" || agent === "complaint_agent") {
    return { key: "complaint", label: "Complaint" };
  }
  if (intent === "refund" || agent === "refund_agent") {
    return { key: "refund", label: "Refund" };
  }
  if (status === "unclear_audio" || status === "stt_error" || status === "error") {
    return { key: "system", label: "System" };
  }
  return { key: "assistant", label: "Assistant" };
}

export function formatTimestamp(date = new Date()) {
  const hours = String(date.getHours()).padStart(2, "0");
  const minutes = String(date.getMinutes()).padStart(2, "0");
  return `${hours}:${minutes}`;
}
