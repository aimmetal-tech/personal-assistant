import { memo, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { motion, useReducedMotion } from "motion/react";

const Body = memo(function Body({ text }: { text: string }) {
  return (
    <div className="reply-markdown">
      <Markdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        components={{
          a: ({ href, children }) =>
            href && /^https?:\/\//i.test(href) ? (
              <a href={href} target="_blank" rel="noopener noreferrer">
                {children}
              </a>
            ) : (
              <>{children}</>
            ),
          img: ({ alt }) => <>{alt}</>,
          table: ({ children }) => (
            <div className="overflow-x-auto">
              <table>{children}</table>
            </div>
          ),
        }}
      >
        {text}
      </Markdown>
    </div>
  );
});

export function Reply({
  text,
  fresh,
  children,
}: {
  text: string;
  fresh: boolean;
  children: React.ReactNode;
}) {
  const reduced = useReducedMotion();
  const [animate] = useState(fresh && !reduced);
  if (!animate) return <Body text={text} />;
  return (
    <div className="relative">
      {fresh && (
        <motion.div
          aria-hidden="true"
          className="absolute inset-x-0 top-0 pointer-events-none"
          initial={{ opacity: 1 }}
          animate={{ opacity: 0, y: -3 }}
          transition={{ duration: 0.13 }}
        >
          {children}
        </motion.div>
      )}
      <motion.div
        className="overflow-clip"
        initial={{ opacity: 0, y: 7, height: 36 }}
        animate={{ opacity: 1, y: 0, height: "auto" }}
        transition={{ duration: 0.32, delay: 0.09, ease: [0.22, 1, 0.36, 1] }}
      >
        <Body text={text} />
      </motion.div>
    </div>
  );
}
