export default function RouteFallback() {
  return (
    <div role="status" aria-label="Loading page" className="flex items-center justify-center min-h-[40vh]">
      <div className="animate-spin h-8 w-8 border-[3px] border-[var(--accent)] border-t-transparent rounded-full" />
    </div>
  );
}
