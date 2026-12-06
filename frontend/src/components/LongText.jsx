import { Fragment } from "react";

export function longTextLengthClass(value = "") {
  const length = String(value).length;
  if (length > 100) return "long-text--extreme";
  if (length > 60) return "long-text--long";
  if (length > 30) return "long-text--medium";
  return "";
}

export function breakableText(value = "") {
  return String(value).replace(/([_.\/-])/g, "$1\u200b");
}

export default function LongText({
  as: Element = "span",
  children,
  className = "",
  compact = false,
  ...props
}) {
  const text = String(children ?? "");
  const lengthClass = longTextLengthClass(text);
  const classes = ["long-text", compact && "long-text--compact", lengthClass, className]
    .filter(Boolean)
    .join(" ");

  return (
    <Element {...props} className={classes} title={text}>
      {text.split(/([_.\/-])/u).map((part, index) => (
        <Fragment key={index}>{part}{/[_.\/-]/u.test(part) && <wbr />}</Fragment>
      ))}
    </Element>
  );
}

