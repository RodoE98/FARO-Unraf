import { Icon } from "./Icon";

export type SesionGuardada = {
  session_id: string;
  inicio: string;
  ultimo: string;
  mensajes: number;
  titulo: string;
};

function fechaCorta(iso: string): string {
  // El backend guarda "YYYY-MM-DD HH:MM:SS" (o ISO): se muestra "dd/mm HH:MM" sin depender de la zona horaria.
  const m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(iso || "");
  return m ? `${m[3]}/${m[2]} ${m[4]}:${m[5]}` : "";
}

type Props = {
  sesiones: SesionGuardada[];
  sessionId: string;
  cargando: boolean;
  abierta: boolean; // sólo importa en pantallas chicas (en escritorio la barra siempre se ve)
  onCerrar: () => void;
  onNuevoChat: () => void;
  onElegir: (codigo: string) => void;
};

/** Barra lateral con los chats anteriores del mismo usuario. Fija a la izquierda en escritorio; en celular es un cajón. */
export function ChatSidebar({ sesiones, sessionId, cargando, abierta, onCerrar, onNuevoChat, onElegir }: Props) {
  const actualGuardada = sesiones.some((s) => s.session_id === sessionId);

  return (
    <>
      {abierta && <div className="md:hidden fixed inset-0 z-[55] bg-black/40" onClick={onCerrar} aria-hidden />}
      <aside
        className={
          "fixed left-0 top-16 bottom-0 z-[60] w-72 md:w-64 flex flex-col gap-2 border-r border-outline-variant/60 bg-white/95 backdrop-blur p-3 " +
          "transition-transform duration-200 md:translate-x-0 md:z-30 " +
          (abierta ? "translate-x-0" : "-translate-x-full")
        }
        aria-label="Chats anteriores"
      >
        <button
          type="button"
          onClick={() => { onNuevoChat(); onCerrar(); }}
          className="flex items-center justify-center gap-2 rounded-xl bg-primary px-4 py-3 text-sm font-bold text-on-primary shadow-sm active:scale-[0.98]"
        >
          <Icon name="add" />
          Nuevo chat
        </button>

        <p className="px-1 pt-2 text-xs font-bold uppercase tracking-wider text-on-surface-variant">Chats anteriores</p>

        <div className="flex-1 overflow-y-auto flex flex-col gap-1" style={{ scrollbarWidth: "thin" }}>
          {!actualGuardada && (
            <div className="rounded-xl border border-primary/40 bg-primary/5 px-3 py-2 text-sm text-primary">
              <span className="font-medium">Chat nuevo</span>
              <span className="block text-xs opacity-70">Todavía sin mensajes</span>
            </div>
          )}
          {sesiones.map((s) => {
            const activa = s.session_id === sessionId;
            return (
              <button
                key={s.session_id}
                type="button"
                onClick={() => { onElegir(s.session_id); onCerrar(); }}
                className={
                  "text-left rounded-xl border px-3 py-2 text-sm transition-colors " +
                  (activa
                    ? "border-primary/40 bg-primary/10 text-primary"
                    : "border-transparent text-on-surface-variant hover:bg-surface-container-highest")
                }
              >
                <span className="block truncate font-medium">{s.titulo || "(sin título)"}</span>
                <span className="block text-xs opacity-70">
                  {fechaCorta(s.ultimo)} · {s.mensajes} {s.mensajes === 1 ? "pregunta" : "preguntas"} · {s.session_id}
                </span>
              </button>
            );
          })}
          {!cargando && sesiones.length === 0 && (
            <p className="px-1 text-sm text-on-surface-variant/80">Todavía no hay chats guardados para este usuario.</p>
          )}
        </div>
      </aside>
    </>
  );
}
