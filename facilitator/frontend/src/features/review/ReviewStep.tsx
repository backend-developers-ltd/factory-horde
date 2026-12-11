import { useId, useState } from "react";
import type { Catalog, Project } from "../../api/types";
import { StepHeading } from "../../ui/StepHeading";
import { useIsMobile } from "../../ui/useIsMobile";
import { StepLayout, type WizardChrome } from "../wizard/StepLayout";
import { StepUnavailable } from "../wizard/StepUnavailable";
import { CostSummary } from "./CostSummary";
import { PaymentForm } from "./PaymentForm";
import { PlanCard } from "./PlanCard";
import "./Review.css";

interface ReviewStepProps {
  project: Project;
  catalog: Catalog;
  chrome: WizardChrome;
}

const TITLE = "Here’s the plan. Does it look right?";

/** Step 5: the summary board with the plan, its estimated cost and the payment that starts the build. */
export function ReviewStep({ project, catalog, chrome }: ReviewStepProps) {
  const isMobile = useIsMobile();
  const paymentTitleId = useId();
  const methods = catalog.payment_methods;
  const [methodCode, setMethodCode] = useState(methods[0]?.code ?? null);
  const selectedMethod = methods.find((method) => method.code === methodCode) ?? null;

  if (project.plan === null) {
    return (
      <StepUnavailable
        chrome={chrome}
        title="There is no plan yet"
        subtitle="The factory makes the plan during the interview."
        target="interview"
        actionLabel="Back to the interview"
      />
    );
  }

  const cost = <CostSummary cost={project.plan.estimated_cost} method={selectedMethod} />;
  const planCard = <PlanCard projectName={project.name} plan={project.plan} />;
  const payment = (title: string) => (
    <section className="card review-payment" aria-labelledby={paymentTitleId}>
      <h2 id={paymentTitleId} className="card__title review-payment__title">
        {title}
      </h2>
      {!isMobile && cost}
      <PaymentForm methods={methods} selected={selectedMethod} onSelect={setMethodCode} stocks={catalog.stocks} />
    </section>
  );

  if (isMobile) {
    return (
      <StepLayout chrome={chrome}>
        <StepHeading title={TITLE} subtitle="Check it before you start." />
        <section className="card review-cost" aria-label="Estimated cost">
          {cost}
        </section>
        {planCard}
        {payment("Payment")}
      </StepLayout>
    );
  }
  return (
    <StepLayout chrome={chrome} aside={payment("Cost and payment")}>
      <StepHeading title={TITLE} subtitle="Check it before you start. This is what the factory will build." />
      {planCard}
    </StepLayout>
  );
}
