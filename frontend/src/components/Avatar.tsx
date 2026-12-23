import still from "../kuakua.webp";
import idle from "../kuakua-idle.webp";

export function Avatar({ alt, className }: { alt: string; className: string }) {
  return (
    <picture className={"block " + className}>
      <source media="(prefers-reduced-motion: no-preference)" srcSet={idle} />
      <img src={still} alt={alt} className="size-full object-contain" />
    </picture>
  );
}
