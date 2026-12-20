import "katex/dist/katex.min.css";

import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import ReactMarkdown, {
  type Components,
  type ExtraProps,
  type Options,
} from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";

type HastElement = NonNullable<ExtraProps["node"]>;
type HastChild = HastElement["children"][number];

export interface MarkdownContentProps {
  content: string;
  variant?: "default" | "thinking";
  className?: string;
}

const ALLOWED_LINK_PROTOCOLS = new Set(["http:", "https:", "mailto:"]);

export function sanitizeHref(rawHref: string | undefined): string | null {
  if (!rawHref) {
    return null;
  }
  const trimmed = rawHref.trim();
  if (!trimmed) {
    return null;
  }
  try {
    const parsed = new URL(trimmed);
    if (!ALLOWED_LINK_PROTOCOLS.has(parsed.protocol.toLowerCase())) {
      return null;
    }
    return parsed.toString();
  } catch {
    return null;
  }
}

function findMatchingDelim(
  src: string,
  fromIndex: number,
  closeChar: ")" | "]",
): number {
  let i = fromIndex;
  while (i < src.length) {
    // Do not cross blank lines so unclosed delimiters while streaming stay bounded
    if (src[i] === "\n" && src[i + 1] === "\n") {
      return -1;
    }
    if (src[i] === "\\") {
      let backslashes = 0;
      while (i + backslashes < src.length && src[i + backslashes] === "\\") {
        backslashes += 1;
      }
      if (backslashes % 2 === 1 && src[i + backslashes] === closeChar) {
        return i + backslashes - 1;
      }
      i += backslashes;
      continue;
    }
    i += 1;
  }
  return -1;
}

function isEscapedAt(src: string, idx: number): boolean {
  let backslashes = 0;
  let cursor = idx - 1;
  while (cursor >= 0 && src[cursor] === "\\") {
    backslashes += 1;
    cursor -= 1;
  }
  return backslashes % 2 === 1;
}

function findMatchingDoubleDollar(src: string, fromIndex: number): number {
  let i = fromIndex;
  while (i < src.length - 1) {
    if (src[i] === "$" && src[i + 1] === "$" && !isEscapedAt(src, i)) {
      return i;
    }
    i += 1;
  }
  return -1;
}

function findNextSingleDollarOnLine(src: string, openIdx: number): number {
  let i = openIdx + 1;
  while (i < src.length) {
    const ch = src[i];
    if (ch === "\n" || ch === "\r" || ch === "`") {
      return -1;
    }
    if (ch === "\\") {
      i += 2;
      continue;
    }
    if (ch === "$") {
      if (src[i + 1] === "$") {
        return -1;
      }
      return i;
    }
    i += 1;
  }
  return -1;
}

const LATEX_COMMAND_RE = /\\(?:[a-zA-Z]+|[,;!|{}])/;
const CURRENCY_PROSE_RE = /^\d[\d,]*(?:\.\d+)?(?:\/[a-zA-Z]+)?(?:\s+|,\s*)[a-zA-Z]{2,}/;
const CURRENCY_UNIT_RATE_RE = /^\d[\d,]*(?:\.\d+)?\/[a-zA-Z]{2,}\b/;
const PROSE_WORDS_RE = /\b[a-z]{2,}\s+[a-z]{2,}\s+[a-z]{2,}\b/;
const SNAKE_CASE_ONLY_RE = /^[a-zA-Z]{2,}(?:_[a-zA-Z0-9]{2,})+$/;
const BRACED_SCRIPT_RE = /[_^]\{[^}]+\}/;
const SUPERSCRIPT_RE = /[A-Za-z0-9)\]]\^(?:-?[A-Za-z0-9]+)/;
const SUBSCRIPT_RE = /(?:^|[^A-Za-z0-9_])[A-Za-z0-9)\]]_(?:[A-Za-z0-9]{1,3})(?=$|[^A-Za-z0-9_])/;
const MATH_REL_OP_RE = /[=<>≤≥≠≈→×÷±∓]/;
const MATH_BIN_OP_RE =
  /[A-Za-z0-9)\]]\s*[+\-*]\s*[A-Za-z0-9(\[]|[A-Za-z0-9)\]]\s+\/\s+[A-Za-z0-9(\[]/;
const COMPACT_CALL_RE = /^[A-Za-z]\([A-Za-z0-9,+\-*/\s]{1,12}\)$/;

function isLikelyInlineLatex(inner: string, afterCloseChar: string | undefined): boolean {
  if (!inner || inner.length > 250) {
    return false;
  }
  if (/^\s|\s$/.test(inner)) {
    return false;
  }
  // Closing `$` followed immediately by a digit indicates a second currency token (e.g. $5 to $10)
  if (afterCloseChar !== undefined && /[0-9]/.test(afterCloseChar)) {
    return false;
  }
  if (LATEX_COMMAND_RE.test(inner)) {
    return true;
  }
  if (
    CURRENCY_PROSE_RE.test(inner) ||
    CURRENCY_UNIT_RATE_RE.test(inner) ||
    PROSE_WORDS_RE.test(inner) ||
    SNAKE_CASE_ONLY_RE.test(inner)
  ) {
    return false;
  }
  return (
    BRACED_SCRIPT_RE.test(inner) ||
    SUPERSCRIPT_RE.test(inner) ||
    SUBSCRIPT_RE.test(inner) ||
    MATH_REL_OP_RE.test(inner) ||
    MATH_BIN_OP_RE.test(inner) ||
    /^[a-zA-Z]$/.test(inner) ||
    COMPACT_CALL_RE.test(inner)
  );
}

/**
 * Convert LaTeX \(...\), \[...\], and currency-safe inline $...$ delimiters outside
 * fenced code blocks and inline code spans into $$...$$ so remark-math (with
 * singleDollarTextMath: false) renders them cleanly without touching $HOME, $50,
 * $5 to $10, or regex anchors like ^[a-z]+$.
 */
export function preprocessLatexDelimiters(markdown: string): string {
  if (
    !markdown ||
    (!markdown.includes("\\(") && !markdown.includes("\\[") && !markdown.includes("$"))
  ) {
    return markdown;
  }

  const out: string[] = [];
  let i = 0;

  while (i < markdown.length) {
    const atLineStart = i === 0 || markdown[i - 1] === "\n";

    // Preserve fenced code blocks (``` or ~~~) verbatim
    if (atLineStart) {
      const rest = markdown.slice(i);
      const fenceMatch = rest.match(/^( {0,3})(`{3,}|~{3,})([^\n]*)/);
      if (fenceMatch) {
        const fence = fenceMatch[2];
        const fenceChar = fence[0];
        const fenceLen = fence.length;
        const firstLineEnd = markdown.indexOf("\n", i);
        if (firstLineEnd === -1) {
          out.push(markdown.slice(i));
          break;
        }
        let cursor = firstLineEnd + 1;
        let closeEnd = markdown.length;
        while (cursor < markdown.length) {
          const lineEnd = markdown.indexOf("\n", cursor);
          const line =
            lineEnd === -1 ? markdown.slice(cursor) : markdown.slice(cursor, lineEnd);
          const closeMatch = line.match(/^ {0,3}(`{3,}|~{3,})[ \t]*$/);
          if (
            closeMatch &&
            closeMatch[1][0] === fenceChar &&
            closeMatch[1].length >= fenceLen
          ) {
            closeEnd = lineEnd === -1 ? markdown.length : lineEnd + 1;
            break;
          }
          if (lineEnd === -1) {
            break;
          }
          cursor = lineEnd + 1;
        }
        out.push(markdown.slice(i, closeEnd));
        i = closeEnd;
        continue;
      }
    }

    // Preserve inline code spans (`...`) verbatim
    if (markdown[i] === "`") {
      let tickCount = 0;
      while (i + tickCount < markdown.length && markdown[i + tickCount] === "`") {
        tickCount += 1;
      }
      const tickRun = "`".repeat(tickCount);
      let searchIdx = i + tickCount;
      let matchedEnd = -1;
      while (searchIdx < markdown.length) {
        const found = markdown.indexOf(tickRun, searchIdx);
        if (found === -1) {
          break;
        }
        const afterFound = found + tickCount;
        if (markdown[found - 1] !== "`" && markdown[afterFound] !== "`") {
          matchedEnd = afterFound;
          break;
        }
        searchIdx = found + 1;
      }
      if (matchedEnd !== -1) {
        out.push(markdown.slice(i, matchedEnd));
        i = matchedEnd;
      } else {
        out.push(tickRun);
        i += tickCount;
      }
      continue;
    }

    // Detect unescaped \( ... \) and \[ ... \]
    if (markdown[i] === "\\") {
      let backslashes = 0;
      while (i + backslashes < markdown.length && markdown[i + backslashes] === "\\") {
        backslashes += 1;
      }
      if (backslashes % 2 === 1) {
        const slashIdx = i + backslashes - 1;
        const nextChar = markdown[slashIdx + 1];
        if (nextChar === "(") {
          const closeSlash = findMatchingDelim(markdown, slashIdx + 2, ")");
          if (closeSlash !== -1) {
            if (backslashes > 1) {
              out.push("\\".repeat(backslashes - 1));
            }
            const inner = markdown.slice(slashIdx + 2, closeSlash);
            out.push(`$$${inner}$$`);
            i = closeSlash + 2;
            continue;
          }
        } else if (nextChar === "[") {
          const closeSlash = findMatchingDelim(markdown, slashIdx + 2, "]");
          if (closeSlash !== -1) {
            if (backslashes > 1) {
              out.push("\\".repeat(backslashes - 1));
            }
            const inner = markdown.slice(slashIdx + 2, closeSlash).trim();
            const needsLeadingBreak = out.length > 0 && !out[out.length - 1].endsWith("\n\n");
            const prefix = needsLeadingBreak ? "\n\n" : "";
            out.push(`${prefix}$$\n${inner}\n$$\n\n`);
            i = closeSlash + 2;
            continue;
          }
        }
      }
      out.push(markdown.slice(i, i + backslashes));
      i += backslashes;
      continue;
    }

    // Preserve $$...$$ blocks verbatim and convert currency-safe inline $...$
    if (markdown[i] === "$" && !isEscapedAt(markdown, i)) {
      if (markdown[i + 1] === "$") {
        const closeDouble = findMatchingDoubleDollar(markdown, i + 2);
        if (closeDouble !== -1) {
          out.push(markdown.slice(i, closeDouble + 2));
          i = closeDouble + 2;
        } else {
          out.push("$$");
          i += 2;
        }
        continue;
      }

      const prevChar = i > 0 ? markdown[i - 1] : "";
      if (!/[A-Za-z0-9_]/.test(prevChar)) {
        const closeSingle = findNextSingleDollarOnLine(markdown, i);
        if (closeSingle !== -1) {
          const inner = markdown.slice(i + 1, closeSingle);
          const afterClose = markdown[closeSingle + 1];
          if (isLikelyInlineLatex(inner, afterClose)) {
            out.push(`$$${inner}$$`);
            i = closeSingle + 1;
            continue;
          }
        }
      }
    }

    out.push(markdown[i]);
    i += 1;
  }

  return out.join("");
}

function extractHastText(node: HastChild | HastElement | undefined): string {
  if (!node) {
    return "";
  }
  if (node.type === "text") {
    return node.value;
  }
  if ("children" in node && Array.isArray(node.children)) {
    return node.children.map((child: HastChild) => extractHastText(child)).join("");
  }
  return "";
}

function extractCodeMetadata(preNode: HastElement | undefined): {
  language: string;
  rawCode: string;
} {
  if (!preNode || !Array.isArray(preNode.children)) {
    return { language: "text", rawCode: "" };
  }
  const codeNode = preNode.children.find(
    (child: HastChild): child is HastElement =>
      child.type === "element" && child.tagName === "code",
  );
  if (!codeNode) {
    return { language: "text", rawCode: extractHastText(preNode) };
  }

  let language = "text";
  const classNames = codeNode.properties?.className;
  if (Array.isArray(classNames)) {
    for (const cls of classNames) {
      const value = String(cls);
      if (value.startsWith("language-") && value.length > 9) {
        language = value.slice(9);
        break;
      }
      if (value.startsWith("lang-") && value.length > 5) {
        language = value.slice(5);
        break;
      }
    }
  }

  const rawCode = extractHastText(codeNode).replace(/\n$/, "");
  return { language, rawCode };
}

function copyTextFallback(text: string): void {
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  document.execCommand("copy");
  document.body.removeChild(textarea);
}

function CodeBlock({
  node,
  children,
}: {
  node?: HastElement;
  children?: ReactNode;
}) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);
  const { language, rawCode } = extractCodeMetadata(node);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopy = async () => {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(rawCode);
      } else {
        copyTextFallback(rawCode);
      }
      setCopied(true);
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
      timerRef.current = window.setTimeout(() => {
        setCopied(false);
      }, 1800);
    } catch {
      try {
        copyTextFallback(rawCode);
        setCopied(true);
      } catch {
        /* ignore clipboard failure in unsupported environments */
      }
    }
  };

  return (
    <div className="md-code-block">
      <div className="md-code-header">
        <span className="md-code-lang">{language}</span>
        <button
          type="button"
          className="md-code-copy-btn"
          aria-label={`Copy ${language} code`}
          onClick={() => void handleCopy()}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="md-code-pre">{children}</pre>
    </div>
  );
}

const REMARK_PLUGINS: NonNullable<Options["remarkPlugins"]> = [
  remarkGfm,
  [remarkMath, { singleDollarTextMath: false }],
];

const REHYPE_PLUGINS: NonNullable<Options["rehypePlugins"]> = [
  rehypeKatex,
  [
    rehypeHighlight,
    {
      detect: false,
      plainText: ["text", "txt", "plaintext", "regex", "math"],
    },
  ],
];

const MARKDOWN_COMPONENTS: Components = {
  a({ href, children }) {
    const safeHref = sanitizeHref(href);
    if (!safeHref) {
      return <span className="md-blocked-link">{children}</span>;
    }
    return (
      <a href={safeHref} target="_blank" rel="noopener noreferrer">
        {children}
      </a>
    );
  },
  pre({ node, children }: ExtraProps & { children?: ReactNode }) {
    return <CodeBlock node={node}>{children}</CodeBlock>;
  },
  code({ className, children }) {
    return <code className={className ? `md-code ${className}` : "md-code"}>{children}</code>;
  },
  table({ children }) {
    return (
      <div className="md-table-wrap">
        <table>{children}</table>
      </div>
    );
  },
};

export const MarkdownContent = memo(function MarkdownContent({
  content,
  variant = "default",
  className,
}: MarkdownContentProps) {
  const prepared = useMemo(() => preprocessLatexDelimiters(content), [content]);
  const rootClass = [
    "md-content",
    variant === "thinking" ? "md-content-thinking" : "",
    className ?? "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={rootClass}>
      <ReactMarkdown
        remarkPlugins={REMARK_PLUGINS}
        rehypePlugins={REHYPE_PLUGINS}
        urlTransform={(url) => sanitizeHref(url) ?? ""}
        components={MARKDOWN_COMPONENTS}
      >
        {prepared}
      </ReactMarkdown>
    </div>
  );
});
