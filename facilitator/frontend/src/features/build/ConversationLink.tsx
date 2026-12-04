import { useState } from "react";
import type { Interview, Plan } from "../../api/types";
import { Dialog } from "../../ui/Dialog";
import { ChatLog } from "../interview/ChatLog";

interface ConversationLinkProps {
  interview: Interview;
  plan: Plan | null;
}

/** Opens the conversation behind the build for reading; nothing can be sent from it. */
export function ConversationLink({ interview, plan }: ConversationLinkProps) {
  const [open, setOpen] = useState(false);
  const close = () => {
    setOpen(false);
  };
  return (
    <>
      <button
        type="button"
        className="link-button build-facts__link"
        onClick={() => {
          setOpen(true);
        }}
      >
        Read the conversation
      </button>
      <Dialog open={open} title="Your conversation with the factory" onClose={close} wide initialFocus="title">
        <div className="dialog__body">
          <ChatLog interview={interview} plan={plan} readOnly />
        </div>
        <div className="dialog__actions">
          <button type="button" className="button button--outline" onClick={close}>
            Close
          </button>
        </div>
      </Dialog>
    </>
  );
}
