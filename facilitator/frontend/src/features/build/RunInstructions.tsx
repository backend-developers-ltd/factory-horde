import { useId } from "react";
import { Markdown } from "../../ui/Markdown";

/** How to run the application, as the factory wrote it. */
export function RunInstructions({ instructions }: { instructions: string | null }) {
  const titleId = useId();
  return (
    <section className="card run-card" aria-labelledby={titleId}>
      <h2 id={titleId} className="card__title">
        How to run it
      </h2>
      {instructions === null ? (
        <p className="muted">The factory sent no instructions. Unzip the file and look for a README.</p>
      ) : (
        <Markdown variant="steps">{instructions}</Markdown>
      )}
    </section>
  );
}
