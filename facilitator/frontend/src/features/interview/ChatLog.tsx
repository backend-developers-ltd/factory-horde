import { useEffect, useRef, type ReactNode } from "react";
import type { Interview, InterviewMessage, Plan } from "../../api/types";
import { FactoryMark } from "../../ui/FactoryMark";
import { ProposalBubble } from "./ProposalBubble";
import "./Interview.css";

interface ChatLogProps {
  interview: Interview;
  plan: Plan | null;
  /** Sends a suggested answer of the latest question; the suggestions are offered only while it is given. */
  onPickSuggestion?: (text: string) => void;
  /** True where the conversation is only read back; the latest plan then does not invite the customer to write. */
  readOnly?: boolean;
}

/** The conversation with the factory, oldest message first. */
export function ChatLog({ interview, plan, onPickSuggestion, readOnly = false }: ChatLogProps) {
  const endRef = useRef<HTMLDivElement>(null);
  const { messages, status } = interview;
  const latest = messages.at(-1);
  const waiting = status === "awaiting_reply";
  const invitesChanges = !readOnly && status === "proposal" && interview.can_send;

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [messages.length, waiting]);

  return (
    <div className="chat">
      <ol className="chat__log" role="log" aria-live="polite" aria-label="Conversation with the factory">
        {messages.map((message) => (
          <ChatMessage
            key={message.id}
            message={message}
            isLatest={message === latest}
            plan={plan}
            invitesChanges={invitesChanges}
          />
        ))}
        {waiting && (
          <FactoryRow>
            <p className="bubble bubble--waiting">
              <span className="typing" aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
              The factory is preparing its reply. This can take a few minutes.
            </p>
          </FactoryRow>
        )}
      </ol>
      {latest?.kind === "question" && onPickSuggestion && (
        <SuggestedAnswers suggestions={latest.suggestions} onPick={onPickSuggestion} />
      )}
      <div ref={endRef} />
    </div>
  );
}

interface SuggestedAnswersProps {
  suggestions: readonly string[];
  onPick: (text: string) => void;
}

function SuggestedAnswers({ suggestions, onPick }: SuggestedAnswersProps) {
  if (suggestions.length === 0) {
    return null;
  }
  return (
    <div className="chat__suggestions" role="group" aria-label="Suggested answers">
      {suggestions.map((suggestion) => (
        <button
          key={suggestion}
          type="button"
          className="chip"
          onClick={() => {
            onPick(suggestion);
          }}
        >
          {suggestion}
        </button>
      ))}
    </div>
  );
}

interface ChatMessageProps {
  message: InterviewMessage;
  isLatest: boolean;
  plan: Plan | null;
  /** True when the factory has no more questions and the customer can still ask it for changes. */
  invitesChanges: boolean;
}

function ChatMessage({ message, isLatest, plan, invitesChanges }: ChatMessageProps) {
  switch (message.kind) {
    case "question":
      return (
        <FactoryRow>
          <p className="bubble bubble--factory">{isLatest ? <strong>{message.text}</strong> : message.text}</p>
        </FactoryRow>
      );
    case "refusal":
      return (
        <FactoryRow>
          <p className="bubble bubble--factory">{message.text}</p>
        </FactoryRow>
      );
    case "proposal":
      return (
        <FactoryRow>
          <ProposalBubble
            message={message}
            plan={message.is_current_proposal ? plan : null}
            invitesChanges={isLatest && invitesChanges}
          />
        </FactoryRow>
      );
    case "answer":
    case "finish":
      return (
        <CustomerRow>
          <p className="bubble bubble--customer">{message.text}</p>
        </CustomerRow>
      );
    case "brief_change":
      return (
        <CustomerRow>
          <p className="bubble bubble--customer bubble--note">{message.text}</p>
        </CustomerRow>
      );
  }
}

function FactoryRow({ children }: { children: ReactNode }) {
  return (
    <li className="chat__row chat__row--factory">
      <span className="chat__avatar" aria-hidden="true">
        <FactoryMark tone="inverse" className="chat__avatar-mark" />
      </span>
      <div className="chat__content">
        <span className="visually-hidden">The factory: </span>
        {children}
      </div>
    </li>
  );
}

function CustomerRow({ children }: { children: ReactNode }) {
  return (
    <li className="chat__row chat__row--customer">
      <div className="chat__content">
        <span className="visually-hidden">You: </span>
        {children}
      </div>
    </li>
  );
}
