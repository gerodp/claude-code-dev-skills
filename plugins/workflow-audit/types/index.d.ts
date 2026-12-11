export type Band =
  | { kind: 'due'; days: number | null }
  | { kind: 'running'; resume: string }
  | { kind: 'ready'; report: string; resume: string; sessionId: string }
  | { kind: 'failed'; log: string; resume: string; sessionId: string }

declare module 'claude-code' {
  interface PluginState {
    'workflow-audit': { band: Band | null }
  }
}
