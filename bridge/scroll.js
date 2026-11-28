({area}) => {
  const scrollable = node =>
    node.clientHeight > 0 && /^(auto|scroll)$/.test(getComputedStyle(node).overflowY);
  let region;
  if (area === "history") {
    const chat = document.querySelector("mw-conversation-container");
    region = [...(chat?.querySelectorAll("mws-bottom-anchored, [role=log]") || [])].find(scrollable);
  } else if (area === "archived") {
    const archive = document.querySelector("mw-archived-conversations");
    const dialog = archive?.closest("mat-dialog-container, [role=dialog]");
    region = [archive, ...(dialog?.querySelectorAll(".mat-mdc-dialog-content, .archived-conv, nav") || [])]
      .filter(Boolean).find(scrollable);
  } else {
    region = [...document.querySelectorAll("nav.conversation-list, cdk-virtual-scroll-viewport")].find(scrollable);
  }
  if (!region) return null;
  const before = region.scrollTop;
  const ceiling = Math.max(0, region.scrollHeight - region.clientHeight);
  if (area === "history") {
    // Google's bottom-anchored timeline requests the preceding page at its top.
    region.scrollTop = 0;
    return {edge: before <= 1, extent: region.scrollHeight};
  }
  // Move one viewport at a time so virtualized lists cannot hide intermediate rows.
  region.scrollTop = Math.min(ceiling, before + Math.max(1, Math.floor(region.clientHeight * 0.8)));
  return {edge: before >= ceiling - 1, extent: region.scrollHeight};
}
