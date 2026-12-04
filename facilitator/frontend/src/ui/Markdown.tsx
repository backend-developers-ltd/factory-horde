import { memo } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import { classNames } from "./classNames";
import "./Markdown.css";

const components: Components = {
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ),
  img: ({ alt }) => alt,
};

interface MarkdownProps {
  children: string;
  /** `steps` draws ordered lists as numbered squares, for run instructions. */
  variant?: "document" | "steps";
}

/**
 * Renders markdown written by a factory.
 *
 * Raw HTML is dropped and images are replaced by their alt text, so factory output cannot inject markup or load
 * content. The component is memoised because parsing a long document is too slow to repeat on every keystroke in a
 * parent's text field.
 */
export const Markdown = memo(function Markdown({ children, variant = "document" }: MarkdownProps) {
  return (
    <div className={classNames("markdown", `markdown--${variant}`)}>
      <ReactMarkdown components={components} skipHtml>
        {children}
      </ReactMarkdown>
    </div>
  );
});
