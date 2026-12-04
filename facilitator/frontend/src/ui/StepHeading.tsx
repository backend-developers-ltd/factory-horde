import { useEffect, useRef, type ReactNode } from "react";
import "./StepHeading.css";

interface StepHeadingProps {
  title: string;
  subtitle: ReactNode;
}

/** The page title; it takes focus when it appears, so keyboard and screen reader users start at the new content. */
export function StepHeading({ title, subtitle }: StepHeadingProps) {
  const titleRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    titleRef.current?.focus({ preventScroll: true });
  }, []);

  return (
    <div className="step-heading">
      <h1 ref={titleRef} className="step-heading__title" tabIndex={-1}>
        {title}
      </h1>
      <p className="step-heading__subtitle">{subtitle}</p>
    </div>
  );
}
