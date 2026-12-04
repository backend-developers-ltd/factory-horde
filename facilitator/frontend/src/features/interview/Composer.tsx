import { useId, type KeyboardEvent } from "react";
import { SendIcon } from "../../ui/icons";

interface ComposerProps {
  value: string;
  onChange: (text: string) => void;
  onSend: (text: string) => void;
  /** False while the factory cannot take a message; typing a draft stays possible. */
  canSend: boolean;
  maxLength: number;
  placeholder: string;
}

/** The message field of the chat; Enter sends and Shift+Enter starts a new line. */
export function Composer({ value, onChange, onSend, canSend, maxLength, placeholder }: ComposerProps) {
  const inputId = useId();
  const sendable = canSend && value.trim() !== "";

  const send = () => {
    if (sendable) {
      onSend(value.trim());
    }
  };

  const sendOnEnter = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      send();
    }
  };

  return (
    <form
      className="composer"
      onSubmit={(event) => {
        event.preventDefault();
        send();
      }}
    >
      <label className="visually-hidden" htmlFor={inputId}>
        Your message to the factory
      </label>
      <textarea
        id={inputId}
        className="composer__input"
        rows={1}
        maxLength={maxLength}
        placeholder={placeholder}
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
        }}
        onKeyDown={sendOnEnter}
      />
      <button type="submit" className="button button--primary composer__send" disabled={!sendable} aria-label="Send">
        <span className="composer__send-text" aria-hidden="true">
          Send
        </span>
        <SendIcon className="button__icon" />
      </button>
    </form>
  );
}
