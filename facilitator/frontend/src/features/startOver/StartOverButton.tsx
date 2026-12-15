import { useState } from "react";
import type { Project } from "../../api/types";
import { privateLinkUrl } from "../../domain/shareLink";
import { useStartOver } from "../../state/projectMutations";
import { Dialog } from "../../ui/Dialog";
import { ErrorNotice } from "../../ui/ErrorNotice";
import "./StartOverButton.css";

interface StartOverButtonProps {
  project: Project;
  appearance: "link" | "button";
}

/** Discards the current draft after the user confirms what will be lost. */
export function StartOverButton({ project, appearance }: StartOverButtonProps) {
  const [open, setOpen] = useState(false);
  const startOver = useStartOver(project.id);

  const close = () => {
    setOpen(false);
    startOver.reset();
  };

  return (
    <>
      <button
        type="button"
        className={appearance === "link" ? "link-button start-over__link" : "button button--outline"}
        onClick={() => {
          setOpen(true);
        }}
      >
        Start over
      </button>
      <Dialog open={open} title="Start over?" onClose={close}>
        <div className="dialog__body">
          {project.private_token === null ? (
            <p>
              Your answers, your conversation with the factory and its plan will be discarded. You can&apos;t
              undo this.
            </p>
          ) : (
            <>
              <p>
                The wizard starts again from the first step, and this project is no longer shown here. Your private
                link brings it back with its conversation, so keep it before you continue:
              </p>
              <p className="start-over__link-text mono">{privateLinkUrl(project.private_token)}</p>
            </>
          )}
          <ErrorNotice error={startOver.error} />
        </div>
        <div className="dialog__actions">
          <button type="button" className="button button--outline" onClick={close}>
            Keep working
          </button>
          <button
            type="button"
            className="button button--primary"
            disabled={startOver.isPending}
            onClick={() => {
              startOver.mutate();
            }}
          >
            Discard and start over
          </button>
        </div>
      </Dialog>
    </>
  );
}
