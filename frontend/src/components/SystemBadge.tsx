import { useState } from 'react';
import { Activity } from 'lucide-react';
import type { SystemMetrics } from '../types/airdesk';

interface SystemBadgeProps {
  system: SystemMetrics;
  hiddenByDock?: boolean;
}

const pct = (n: number | undefined): string => (n == null || !Number.isFinite(n) ? '—' : `${Math.round(n)}%`);

export default function SystemBadge({ system, hiddenByDock = false }: SystemBadgeProps) {
  const [expanded, setExpanded] = useState(true);

  const isUnifiedGpu = Boolean(system.gpuAvailable && system.gpuUnifiedMemory);
  const vram =
    !isUnifiedGpu && system.vramUsedGb != null && system.vramTotalGb != null && system.vramTotalGb > 0
      ? `${system.vramUsedGb.toFixed(1)}/${Math.round(system.vramTotalGb)}G`
      : null;

  const hot = (system.gpuTempC ?? 0) >= 82 || system.cpuPercent >= 92;

  return (
    <button
      type="button"
      onClick={() => setExpanded((value) => !value)}
      disabled={hiddenByDock}
      aria-expanded={expanded}
      aria-label={expanded ? '收起系统状态' : '展开系统状态'}
      aria-hidden={hiddenByDock}
      className={`ad-glass fixed bottom-5 right-5 z-20 flex h-10 items-center overflow-hidden rounded-full transition-[opacity,transform,scale,padding] duration-[550ms] ease-[cubic-bezier(0.22,1,0.36,1)] ${
        hiddenByDock ? 'pointer-events-none opacity-0' : 'opacity-55 hover:opacity-85 active:scale-[0.96]'
      }`}
      style={{
        transform: hiddenByDock ? 'translate3d(0,12px,0) scale(0.95)' : undefined,
        paddingLeft: expanded ? 14 : 0,
        paddingRight: expanded ? 16 : 0,
        width: expanded ? undefined : 40,
        justifyContent: expanded ? undefined : 'center',
      }}
    >
      <Activity
        className={`h-[14px] w-[14px] shrink-0 ${hot ? 'text-[#f5b862]' : 'text-white/60'}`}
        strokeWidth={1.8}
      />
      {expanded && (
        <span className="ad-rise ml-2.5 flex items-center gap-2 whitespace-nowrap font-mono text-[11px] tabular-nums tracking-tight text-white/75">
          <span>
            <span className="text-white/40">CPU </span>
            {pct(system.cpuPercent)}
          </span>
          <span className="text-white/25">·</span>
          {system.gpuAvailable ? (
            <>
              <span>
                <span className="text-white/40">GPU </span>
                {pct(system.gpuPercent)}
              </span>
              {isUnifiedGpu ? (
                <>
                  <span className="text-white/25">·</span>
                  <span>
                    <span className="text-white/40">RAM </span>
                    {pct(system.ramPercent)}
                  </span>
                </>
              ) : (
                vram && (
                  <>
                    <span className="ad-sys-vram text-white/25">·</span>
                    <span className="ad-sys-vram">
                      <span className="text-white/40">VRAM </span>
                      {vram}
                    </span>
                  </>
                )
              )}
              {system.gpuTempC != null && (
                <>
                  <span className="text-white/25">·</span>
                  <span className={system.gpuTempC >= 82 ? 'text-[#f7cd8f]' : undefined}>
                    {Math.round(system.gpuTempC)}°C
                  </span>
                </>
              )}
            </>
          ) : (
            <span>
              <span className="text-white/40">RAM </span>
              {pct(system.ramPercent)}
            </span>
          )}
        </span>
      )}
    </button>
  );
}
