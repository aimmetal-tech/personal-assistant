export function Plane({ size = 34 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 48 48"
      fill="none"
      aria-hidden="true"
    >
      <path d="M3 21 43 5 32 43 20 31 13 36 12 26Z" fill="#9ca6ff" />
      <path d="M4 21 43 5 17 26Z" fill="#7c8aff" />
      <path d="m17 26-4 10 9-6L43 5Z" fill="#3446c6" />
      <path d="m19 27 13 16L43 5Z" fill="#5867f1" />
      <path
        d="M4 21 43 5 19 27l-6 9 3-10Z"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinejoin="round"
        className="text-background"
      />
    </svg>
  );
}
