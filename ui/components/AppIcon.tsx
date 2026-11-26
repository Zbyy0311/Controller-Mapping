export default function AppIcon({ size = 24 }: { size?: number }) {
  return <img className="app-brand-icon" src="./assets/icon.png" width={size} height={size} alt="" aria-hidden="true" draggable={false} />;
}
