import { Fragment, type KeyboardEvent, type MouseEvent } from "react";
import { Link, useNavigate } from "react-router";
import { t } from "../i18n";

/** The author page: everything this person made in the libraries (0.35). */
export function authorPath(name: string): string {
  return `/author?name=${encodeURIComponent(name.trim())}`;
}

/** Author names, each opening the author page. `inCard`: inside a card that is itself a link (a link cannot hold
 *  another link), so the names are spans that navigate on their own and keep the card from opening. */
export function AuthorLinks({ names, inCard, separator = ", " }: { names: string[]; inCard?: boolean; separator?: string }) {
  const navigate = useNavigate();
  const list = names.filter((n) => n && n.trim());
  if (!list.length) return null;
  return (
    <>
      {list.map((name, i) => (
        <Fragment key={`${name}-${i}`}>
          {i > 0 && separator}
          {inCard ? (
            <span
              role="link"
              tabIndex={0}
              className="author-link"
              title={t("Other works by {name}", { name })}
              onClick={(e: MouseEvent) => {
                e.preventDefault();
                e.stopPropagation();
                navigate(authorPath(name));
              }}
              onKeyDown={(e: KeyboardEvent) => {
                if (e.key !== "Enter" && e.key !== " ") return;
                e.preventDefault();
                e.stopPropagation();
                navigate(authorPath(name));
              }}
            >
              {name}
            </span>
          ) : (
            <Link className="author-link" to={authorPath(name)} title={t("Other works by {name}", { name })}>
              {name}
            </Link>
          )}
        </Fragment>
      ))}
    </>
  );
}
