() => {
  const byText = node => node?.innerText?.trim() || node?.textContent?.trim() || "";
  const chat = document.querySelector("mw-conversation-container");
  const header = chat?.querySelector("mws-header");
  const inboxList = document.querySelector("nav.conversation-list, mws-conversation-list, mw-conversations-list, mw-main-nav");
  const archive = document.querySelector("mw-archived-conversations");
  const archived = Boolean(archive?.getClientRects().length);
  const list = archived ? archive : inboxList;
  const inbox = /^(\/web\/(?:u\/[0-9]+\/)?conversations)(?:\/[A-Za-z0-9_.:-]{1,120})?\/?$/
    .exec(location.pathname)?.[1];
  const threads = Array.from(list?.querySelectorAll("a[href]") || [], anchor => {
    const to = new URL(anchor.href);
    if (to.origin !== location.origin || to.search || to.hash || chat?.contains(anchor)) return null;
    if (!inbox || !to.pathname.startsWith(inbox + "/")) return null;
    const link = /^([A-Za-z0-9_.:-]{1,120})\/?$/.exec(to.pathname.slice(inbox.length + 1));
    if (!link || !anchor.getClientRects().length) return null;
    return {id: link[1], label: byText(anchor), revision: anchor.getAttribute("aria-label") || ""};
  }).filter(Boolean);
  const messages = Array.from(chat?.querySelectorAll("mws-message-wrapper[msg-id]") || [], wrapper => {
    const parts = [...wrapper.querySelectorAll("mws-text-message-part")];
    const labels = parts.map(part => part.getAttribute("aria-label") || "");
    const time = wrapper.querySelector("time[datetime]")?.getAttribute("datetime") || "";
    let stamp = time ? Date.parse(time) : NaN;
    let sender = "";
    let sent = false, received = false;
    const direction = wrapper.getAttribute("is-outgoing");
    for (const label of labels) {
      sent ||= /\bSent on\b/.test(label);
      received ||= /\bReceived on\b/.test(label);
      sender ||= /^(.+?)\s+(?:said|sent)\b/.exec(label)?.[1] || "";
      const dates = [...label.matchAll(/\b(?:Sent|Received) on ([^.]+)\.(?:\s|$)/g)];
      const date = dates.at(-1)?.[1];
      if (!Number.isFinite(stamp) && date) stamp = Date.parse(date.replace(/\s+at\s+/i, " "));
    }
    return {
      id: wrapper.getAttribute("msg-id"),
      text: parts.map(byText).filter(Boolean).join("\n"),
      stamp: Number.isFinite(stamp) ? stamp : null,
      sender,
      outgoing: direction === "true" ? true : direction === "false" ? false :
        sent !== received ? sent : null,
    };
  });
  const explicitNumbers = Array.from(header?.querySelectorAll('a[href^="tel:"]') || [],
    a => a.getAttribute("href").slice(4));
  return {
    heading: byText(header?.querySelector("h1, h2, [role=heading]")),
    header_label: header?.getAttribute("aria-label") || "",
    group: Boolean(header?.querySelector("[data-group-conversation]")),
    explicit_numbers: explicitNumbers,
    ready: Boolean(inbox) && (threads.length > 0 || Boolean(list)),
    chat_visible: Boolean(chat),
    archived,
    threads,
    messages,
  };
}
