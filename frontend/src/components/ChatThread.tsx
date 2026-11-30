import { useLayoutEffect, useRef } from "react";
import { type ChatMessage } from "../lib/chats";
import "./ChatThread.css";

export function ChatThread({ messages, busy }: { messages: ChatMessage[]; busy: boolean }) {
  const list = useRef<HTMLOListElement>(null);
  const last = messages.at(-1);

  useLayoutEffect(() => {
    const el = list.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages.length, last?.id, last?.text]);

  if (!messages.length) {
    return <p className="muted chat-empty">Ask about your notes and files. Past chats stay in the list.</p>;
  }
  return (
    <ol ref={list} className="chat-thread">
      {messages.map((msg) => (
        <li key={msg.id} className={msg.role === "user" ? "msg user" : "msg assistant"}>
          <p className={busy && msg.id === last?.id && msg.role === "assistant" ? "streaming" : undefined}>{msg.text}</p>
        </li>
      ))}
    </ol>
  );
}
