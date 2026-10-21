import base64
import re
import shlex
import logging
import textwrap
from datetime import datetime, timezone


REMOTE_RUNS_DIRECTORY = ".vfm-cob/runs"
_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_MAX_REMOTE_CHUNK = 16 * 1024
logger = logging.getLogger(__name__)


def _interactive_shell_worker():
    return textwrap.dedent(
        r"""#!/bin/bash
        set -u

        RUN_DIR=$1
        OUTPUT_PATH=$2
        REQUEST_PATH="$RUN_DIR/shell.request"
        RESULT_PATH="$RUN_DIR/shell.result"
        INPUT_PATH="$RUN_DIR/shell.input"
        CHILD_PID_PATH="$RUN_DIR/shell.pid"
        CHILD_PID=

        write_result() {
          printf '%s|%s|%s\n' "$1" "$2" "$3" > "$RESULT_PATH.tmp"
          mv "$RESULT_PATH.tmp" "$RESULT_PATH"
        }

        stop_child() {
          if [ -n "$CHILD_PID" ]; then
            CHILD_PGID=$(ps -o pgid= --ppid "$CHILD_PID" 2>/dev/null | tr -d ' ' | head -n 1)
            if [[ "$CHILD_PGID" =~ ^[0-9]+$ ]]; then
              kill -TERM -- "-$CHILD_PGID" 2>/dev/null || true
            fi
            kill -TERM "$CHILD_PID" 2>/dev/null || true
            sleep 1
            if [[ "$CHILD_PGID" =~ ^[0-9]+$ ]]; then
              kill -KILL -- "-$CHILD_PGID" 2>/dev/null || true
            fi
            kill -KILL "$CHILD_PID" 2>/dev/null || true
            wait "$CHILD_PID" 2>/dev/null || true
            CHILD_PID=
          fi
          rm -f "$CHILD_PID_PATH" "$INPUT_PATH"
        }

        trap 'stop_child; exit 143' TERM HUP INT

        start_child() {
          if ! command -v script >/dev/null 2>&1; then
            printf '%s\n' '[COB] Interactive JSH/T24 requires the script utility on the remote host.' >> "$OUTPUT_PATH"
            return 1
          fi
          rm -f "$INPUT_PATH"
          if ! mkfifo "$INPUT_PATH"; then
            printf '%s\n' '[COB] Could not create interactive shell input pipe.' >> "$OUTPUT_PATH"
            return 1
          fi
          exec 9<>"$INPUT_PATH"
          TERM=xterm script -q -f -c 'bash --noprofile --norc -i' /dev/null \
            < "$INPUT_PATH" >> "$OUTPUT_PATH" 2>&1 &
          CHILD_PID=$!
          printf '%s\n' "$CHILD_PID" > "$CHILD_PID_PATH"
        }

        execute_request() {
          REQUEST_ID=$1
          TIMEOUT=$2
          ENCODED_COMMAND=$3
          ENCODED_EXPECTED=$4
          START_OFFSET=$(wc -c < "$OUTPUT_PATH")

          if [ -z "$CHILD_PID" ]; then
            if ! start_child; then
              write_result "$REQUEST_ID" error 1
              return
            fi
          fi

          COMMAND_TEXT=$(printf '%s' "$ENCODED_COMMAND" | base64 -d 2>/dev/null) || {
            write_result "$REQUEST_ID" error 1
            return
          }
          EXPECTED_PATTERN=$(printf '%s' "$ENCODED_EXPECTED" | base64 -d 2>/dev/null) || {
            write_result "$REQUEST_ID" error 1
            return
          }
          printf '%s\r' "$COMMAND_TEXT" >&9

          DEADLINE=$(( $(date +%s) + TIMEOUT ))
          LAST_OUTPUT_SIZE=$START_OFFSET
          LAST_OUTPUT_TIME=$(date +%s)
          while [ "$(date +%s)" -lt "$DEADLINE" ]; do
            CHILD_STATE=$(ps -o stat= -p "$CHILD_PID" 2>/dev/null || true)
            if [ -z "$CHILD_STATE" ] || [[ "$CHILD_STATE" =~ ^[[:space:]]*Z ]]; then
              wait "$CHILD_PID"
              CHILD_STATUS=$?
              CHILD_PID=
              rm -f "$CHILD_PID_PATH"
              write_result "$REQUEST_ID" exit "$CHILD_STATUS"
              return
            fi

            CURRENT_OUTPUT_SIZE=$(wc -c < "$OUTPUT_PATH")
            if [ "$CURRENT_OUTPUT_SIZE" -gt "$LAST_OUTPUT_SIZE" ]; then
              LAST_OUTPUT_SIZE=$CURRENT_OUTPUT_SIZE
              LAST_OUTPUT_TIME=$(date +%s)
            fi

            OUTPUT_DELTA=$(tail -c +$((START_OFFSET + 1)) "$OUTPUT_PATH" 2>/dev/null |
              tr '\r' '\n' | sed -E 's/\x1B\[[0-9;]*[[:alpha:]]//g' | tail -n 20)
            if printf '%s\n' "$OUTPUT_DELTA" |
              grep -aE -- '-->[[:space:]]*$' >/dev/null 2>&1; then
              sleep 0.2
              write_result "$REQUEST_ID" prompt 0
              return
            fi
            if [ -n "$EXPECTED_PATTERN" ] && printf '%s\n' "$OUTPUT_DELTA" |
              grep -aE -- "$EXPECTED_PATTERN" >/dev/null 2>&1; then
              write_result "$REQUEST_ID" expected 0
              return
            fi
            if printf '%s\n' "$OUTPUT_DELTA" |
              grep -aiE 'AWAITING APPLICATION|SELECT APPLICATION' >/dev/null 2>&1; then
              write_result "$REQUEST_ID" screen 0
              return
            fi
            if printf '%s\n' "$OUTPUT_DELTA" |
              grep -aiE 'sudo:|sorry, try again|not in the sudoers|command not found|No such file or directory' >/dev/null 2>&1; then
              write_result "$REQUEST_ID" exit 1
              return
            fi
            if [ "$CURRENT_OUTPUT_SIZE" -gt "$START_OFFSET" ] &&
              [ $(( $(date +%s) - LAST_OUTPUT_TIME )) -ge 2 ]; then
              write_result "$REQUEST_ID" quiet 0
              return
            fi
            sleep 0.1
          done

          stop_child
          write_result "$REQUEST_ID" timeout 124
        }

        while :; do
          if [ ! -f "$REQUEST_PATH" ]; then
            sleep 0.05
            continue
          fi
          IFS='|' read -r REQUEST_ID TIMEOUT ENCODED_COMMAND ENCODED_EXPECTED < "$REQUEST_PATH"
          rm -f "$REQUEST_PATH"
          if [ "$REQUEST_ID" = stop ]; then
            stop_child
            exit 0
          fi
          case "$REQUEST_ID:$TIMEOUT" in
            *[!0-9:]*|:*) continue ;;
          esac
          execute_request "$REQUEST_ID" "$TIMEOUT" "$ENCODED_COMMAND" "$ENCODED_EXPECTED"
        done
        """
    ).strip()


def _remote_directory(run_id):
    run_id = str(run_id).replace("-", "")
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError("Invalid COB run identifier.")
    return f'"$HOME/{REMOTE_RUNS_DIRECTORY}/{run_id}"'


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sudo_function():
    return "\n".join(
        [
            "sudo() {",
            '  if [ -n "$SUDO_ASKPASS" ] && [ -x "$SUDO_ASKPASS" ]; then',
            '    command sudo -A "$@"',
            "  else",
            '    command sudo -n "$@"',
            "  fi",
            "  SUDO_STATUS=$?",
            '  if [ "$SUDO_STATUS" -ne 0 ]; then',
            "    printf '%s\\n' 'sudo failed. Configure T24_COB_SUDO_PASSWORD (or T24_COB_<ENV>_SUDO_PASSWORD), or allow this command through sudoers with NOPASSWD.' >&2",
            "  fi",
            '  return "$SUDO_STATUS"',
            "}",
        ]
    )


def build_runner_script(run_id, steps, sudo_password_file=""):
    """Build a private, self-contained shell runner for validated COB steps."""
    run_id = str(run_id).replace("-", "")
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError("Invalid COB run identifier.")

    directory = f'"$HOME/{REMOTE_RUNS_DIRECTORY}/{run_id}"'
    script = [
        "#!/bin/bash",
        "umask 077",
        f"RUN_DIR={directory}",
        'OUT="$RUN_DIR/output.log"',
        'STATE="$RUN_DIR/state"',
        'EVENTS="$RUN_DIR/events.log"',
        'CONTROL="$RUN_DIR/control"',
        'SUDO_CHILD_PID_FILE="$RUN_DIR/sudo-child.pid"',
        'SHELL_PID_FILE="$RUN_DIR/shell.pid"',
        'SUDO_ASKPASS="$RUN_DIR/sudo-askpass.sh"',
        "export SUDO_CHILD_PID_FILE",
        "export SHELL_PID_FILE",
        "export SUDO_ASKPASS",
        "export TERM=xterm",
        f"SUDO_PASSWORD_FILE={shlex.quote(sudo_password_file)}",
        'if [ -n "$SUDO_PASSWORD_FILE" ] && [ -f "$SUDO_PASSWORD_FILE" ]; then',
        '  printf \'#!/bin/sh\\ncat "%s"\\n\' "$SUDO_PASSWORD_FILE" > "$SUDO_ASKPASS"',
        '  chmod 700 "$SUDO_ASKPASS"',
        "else",
        '  rm -f "$SUDO_ASKPASS"',
        "fi",
        "FAILED=0",
        "ABORTED=0",
        'printf "%s\\n" "$$" > "$RUN_DIR/pid"',
        _sudo_function(),
        "export -f sudo",
        'cleanup_secret() { if [ -n "$SHELL_WORKER_PID" ]; then stop_shell_worker; fi; rm -f "$SUDO_CHILD_PID_FILE" "$SHELL_PID_FILE" "$SUDO_ASKPASS"; if [ -n "$SUDO_PASSWORD_FILE" ]; then rm -f "$SUDO_PASSWORD_FILE"; rmdir "$(dirname "$SUDO_PASSWORD_FILE")" 2>/dev/null || true; fi; }',
        "trap cleanup_secret EXIT",
        "trap 'exit 129' HUP",
        "trap 'exit 130' INT",
        "trap 'exit 143' TERM",
        "write_state() { printf '%s|%s|%s\\n' \"$1\" \"$2\" \"$3\" > \"$STATE.tmp\" && mv \"$STATE.tmp\" \"$STATE\"; }",
        "log() { printf '%s [COB] %s\\n' \"$(date -u '+%Y-%m-%dT%H:%M:%SZ')\" \"$*\" >> \"$OUT\"; }",
        "event() { printf '%s\\t%s\\t%s\\t%s\\n' \"$(date -u '+%Y-%m-%dT%H:%M:%SZ')\" \"$1\" \"$2\" \"$3\" >> \"$EVENTS\"; }",
        "take_control() { [ -f \"$CONTROL\" ] || return 1; ACTION=$(cat \"$CONTROL\" 2>/dev/null); rm -f \"$CONTROL\"; return 0; }",
        "signal_command() {",
        '  SIGNAL="$1"',
        '  kill -"$SIGNAL" -- -"$COMMAND_PID" 2>/dev/null || true',
        '  SUDO_PID=$(cat "$SUDO_CHILD_PID_FILE" 2>/dev/null || true)',
        '  if [[ "$SUDO_PID" =~ ^[0-9]+$ ]]; then kill -"$SIGNAL" -- -"$SUDO_PID" 2>/dev/null || true; fi',
        '  SHELL_PID=$(cat "$SHELL_PID_FILE" 2>/dev/null || true)',
        '  if [[ "$SHELL_PID" =~ ^[0-9]+$ ]]; then',
        '    SHELL_CHILD_PGID=$(ps -o pgid= --ppid "$SHELL_PID" 2>/dev/null | tr -d " " | head -n 1)',
        '    if [[ "$SHELL_CHILD_PGID" =~ ^[0-9]+$ ]]; then kill -"$SIGNAL" -- -"$SHELL_CHILD_PGID" 2>/dev/null || true; fi',
        '    kill -"$SIGNAL" "$SHELL_PID" 2>/dev/null || true',
        '  fi',
        "}",
        "pause_waiting() {",
        '  WAIT_STATE="$1"',
        '  write_state paused "$STEP_INDEX" "${ATTEMPT:-0}"',
        '  log "Paused while waiting: $STEP_NAME"',
        '  while [ -f "$CONTROL" ] && [ "$(cat "$CONTROL" 2>/dev/null)" = pause ]; do sleep 1; done',
        '  if [ -f "$CONTROL" ] && [ "$(cat "$CONTROL" 2>/dev/null)" = abort ]; then rm -f "$CONTROL"; ABORTED=1; return 1; fi',
        '  if [ -f "$CONTROL" ] && [ "$(cat "$CONTROL" 2>/dev/null)" = resume ]; then rm -f "$CONTROL"; fi',
        '  write_state "$WAIT_STATE" "$STEP_INDEX" "${ATTEMPT:-0}"',
        "}",
        "write_state running -1 0",
        'log "Run started: ' + run_id + '"',
    ]
    script.extend(
        [
            "cat > \"$RUN_DIR/shell-worker.sh\" <<'VFM_SHELL_WORKER'",
            *_interactive_shell_worker().splitlines(),
            "VFM_SHELL_WORKER",
            "SHELL_ACTIVE=0",
            "SHELL_WORKER_PID=",
            "SHELL_REQUEST_ID=0",
            "start_shell_worker() {",
            '  rm -f "$RUN_DIR/shell.request" "$RUN_DIR/shell.result" "$RUN_DIR/shell-worker.pid" "$SHELL_PID_FILE" "$SUDO_CHILD_PID_FILE"',
            '  setsid bash "$RUN_DIR/shell-worker.sh" "$RUN_DIR" "$OUT" </dev/null >>"$RUN_DIR/shell-worker.log" 2>&1 &',
            '  SHELL_WORKER_PID=$!',
            '  printf "%s\\n" "$SHELL_WORKER_PID" > "$RUN_DIR/shell-worker.pid"',
            "  for _ in 1 2 3 4 5; do",
            '    kill -0 "$SHELL_WORKER_PID" 2>/dev/null && return 0',
            "    sleep 0.1",
            "  done",
            "  return 1",
            "}",
            "discard_shell_worker() {",
            '  [ -n "$SHELL_WORKER_PID" ] || return 0',
            '  wait "$SHELL_WORKER_PID" 2>/dev/null || true',
            '  rm -f "$RUN_DIR/shell-worker.pid" "$SHELL_PID_FILE" "$SUDO_CHILD_PID_FILE"',
            "  SHELL_WORKER_PID=",
            "  SHELL_ACTIVE=0",
            "}",
            "request_shell_step() {",
            '  SHELL_REQUEST_ID=$((SHELL_REQUEST_ID + 1))',
            '  REQUEST_ID="$SHELL_REQUEST_ID"',
            '  ENCODED_COMMAND=$(printf "%s" "$COMMAND" | base64 | tr -d "\\n")',
            '  ENCODED_EXPECTED=$(printf "%s" "$STEP_EXPECTED" | base64 | tr -d "\\n")',
            '  printf "%s|%s|%s|%s\\n" "$REQUEST_ID" "$STEP_TIMEOUT" "$ENCODED_COMMAND" "$ENCODED_EXPECTED" > "$RUN_DIR/shell.request.tmp"',
            '  mv "$RUN_DIR/shell.request.tmp" "$RUN_DIR/shell.request"',
            "  while :; do",
            '    if [ -f "$RUN_DIR/shell.result" ]; then',
            '      IFS="|" read -r RESULT_ID RESULT_STATUS RESULT_CODE < "$RUN_DIR/shell.result"',
            '      if [ "$RESULT_ID" = "$REQUEST_ID" ]; then',
            '        rm -f "$RUN_DIR/shell.result"',
            '        case "$RESULT_STATUS" in',
            '          prompt|expected|screen|quiet) RESULT=0 ;;',
            '          exit) RESULT="$RESULT_CODE" ;;',
            '          timeout) RESULT=124 ;;',
            '          *) RESULT=1 ;;',
            "        esac",
            "        return 0",
            "      fi",
            "    fi",
            '    WORKER_STATE=$(ps -o stat= -p "$SHELL_WORKER_PID" 2>/dev/null || true)',
            '    if ! kill -0 "$SHELL_WORKER_PID" 2>/dev/null || [[ "$WORKER_STATE" =~ ^[[:space:]]*Z ]]; then',
            '      wait "$SHELL_WORKER_PID" 2>/dev/null || true',
            '      if [ -s "$RUN_DIR/shell-worker.log" ]; then cat "$RUN_DIR/shell-worker.log" >> "$OUT"; fi',
            '      rm -f "$RUN_DIR/shell-worker.pid" "$SHELL_PID_FILE" "$SUDO_CHILD_PID_FILE"',
            '      SHELL_WORKER_PID=',
            '      SHELL_ACTIVE=0',
            '      RESULT=1',
            "      return 0",
            "    fi",
            "    if take_control; then",
            '      case "$ACTION" in',
            "        pause)",
            '          signal_command STOP',
            '          write_state paused "$STEP_INDEX" "$ATTEMPT"',
            '          log "Paused during step: $STEP_NAME"',
            "          while :; do",
            "            sleep 1",
            "            if take_control; then",
            '              case "$ACTION" in',
            "                resume)",
            '                  signal_command CONT',
            '                  write_state running "$STEP_INDEX" "$ATTEMPT"',
            '                  log "Resumed step: $STEP_NAME"',
            "                  break",
            "                  ;;",
            "                abort)",
            '                  signal_command TERM',
            "                  sleep 1",
            '                  signal_command KILL',
            '                  wait "$COMMAND_PID" 2>/dev/null || true',
            "                  discard_shell_worker",
            "                  ABORTED=1",
            "                  return 1",
            "                  ;;",
            "              esac",
            "            fi",
            "          done",
            "          ;;",
            "        abort)",
            '          signal_command TERM',
            "          sleep 1",
            '          signal_command KILL',
            '          wait "$COMMAND_PID" 2>/dev/null || true',
            "          discard_shell_worker",
            "          ABORTED=1",
            "          return 1",
            "          ;;",
            "      esac",
            "    fi",
            "    sleep 0.2",
            "  done",
            "}",
            "stop_shell_worker() {",
            '  [ -n "$SHELL_WORKER_PID" ] || return 0',
            '  COMMAND_PID="$SHELL_WORKER_PID"',
            '  signal_command TERM',
            "  sleep 0.2",
            '  signal_command KILL',
            '  wait "$SHELL_WORKER_PID" 2>/dev/null || true',
            '  rm -f "$RUN_DIR/shell-worker.pid" "$SHELL_PID_FILE" "$SUDO_CHILD_PID_FILE"',
            "  SHELL_WORKER_PID=",
            "}",
        ]
    )

    for index, step in enumerate(steps):
        if not step["on"]:
            continue
        name = shlex.quote(step["name"])
        command = shlex.quote(step["command"])
        expected = shlex.quote(step["expected"])
        timeout = int(step.get("timeout", 300))
        script.extend(
            [
                "SKIP_STEP=0",
                f"STEP_NAME={name}",
                f"STEP_INDEX={index}",
                "while [ -f \"$CONTROL\" ] && [ \"$(cat \"$CONTROL\" 2>/dev/null)\" = pause ]; do write_state paused \"$STEP_INDEX\" 0; sleep 1; done",
                'if [ -f "$CONTROL" ] && [ "$(cat "$CONTROL" 2>/dev/null)" = abort ]; then rm -f "$CONTROL"; ABORTED=1; break; fi',
                'log "Step started: $STEP_NAME"',
                'event "$STEP_INDEX" running "$STEP_NAME"',
            ]
        )

        if step["manual"]:
            script.extend(
                [
                    'write_state waiting_manual "$STEP_INDEX" 0',
                    'log "Waiting for operator confirmation: $STEP_NAME"',
                    "while :; do",
                    "  if take_control; then",
                    '    case "$ACTION" in',
                    '      confirm) event "$STEP_INDEX" success "$STEP_NAME confirmed by operator"; break ;;',
                    '      skip) event "$STEP_INDEX" skipped "$STEP_NAME skipped by operator"; break ;;',
                    "      pause) pause_waiting waiting_manual || break ;;",
                    "      abort) ABORTED=1; break ;;",
                    "    esac",
                    "  fi",
                    "  sleep 1",
                    "done",
                    'if [ "$ABORTED" -eq 1 ]; then break; fi',
                ]
            )
            continue

        script.extend(
            [
                f"COMMAND={command}",
                f"STEP_EXPECTED={expected}",
                "ATTEMPT=0",
                "STEP_TIMEOUT=" + str(timeout),
                "while :; do",
                '  write_state running "$STEP_INDEX" "$ATTEMPT"',
                '  START_OFFSET=$(wc -c < "$OUT")',
                "  RESULT=0",
                '  if [ "$SHELL_ACTIVE" -eq 1 ] || [[ "$COMMAND" =~ ^[[:space:]]*sudo[[:space:]]+-u[[:space:]]+[[:alnum:]_.-]+[[:space:]]+-i([[:space:]]|$) ]]; then',
                '    if [ "$SHELL_ACTIVE" -eq 0 ]; then start_shell_worker || RESULT=1; if [ "$RESULT" -eq 0 ]; then SHELL_ACTIVE=1; fi; fi',
                '    COMMAND_PID="$SHELL_WORKER_PID"',
                '    if [ "$RESULT" -eq 0 ]; then request_shell_step || RESULT=1; fi',
                "  else",
                '    log "COMMAND: $COMMAND"',
                '    setsid bash -c "$COMMAND" >> "$OUT" 2>&1 &',
                "    COMMAND_PID=$!",
                '    while kill -0 "$COMMAND_PID" 2>/dev/null; do',
                "      if take_control; then",
                '        case "$ACTION" in',
                "          pause)",
                '            if kill -0 "$COMMAND_PID" 2>/dev/null; then',
                '              signal_command STOP',
                '              write_state paused "$STEP_INDEX" "$ATTEMPT"',
                '              log "Paused during step: $STEP_NAME"',
                "              while :; do",
                "                sleep 1",
                "                if take_control; then",
                '                  case "$ACTION" in',
                "                    resume)",
                '                      signal_command CONT',
                '                      write_state running "$STEP_INDEX" "$ATTEMPT"',
                '                      log "Resumed step: $STEP_NAME"',
                "                      break",
                "                      ;;",
                "                    abort)",
                '                      signal_command TERM',
                "                      sleep 1",
                '                      signal_command KILL',
                '                      wait "$COMMAND_PID" 2>/dev/null || true',
                "                      ABORTED=1",
                "                      break",
                "                      ;;",
                "                  esac",
                "                fi",
                "              done",
                "            fi",
                "            ;;",
                "          abort)",
                '            signal_command TERM',
                "            sleep 1",
                '            signal_command KILL',
                '            wait "$COMMAND_PID" 2>/dev/null || true',
                "            ABORTED=1",
                "            break",
                "            ;;",
                "        esac",
                "      fi",
                "      sleep 0.25",
                "    done",
                '    if [ "$ABORTED" -ne 1 ]; then wait "$COMMAND_PID"; RESULT=$?; fi',
                "  fi",
                '  if [ "$ABORTED" -eq 1 ]; then break; fi',
                f"  if [ \"$RESULT\" -eq 0 ] && [ -n {expected} ]; then tail -c +$((START_OFFSET + 1)) \"$OUT\" | grep -E -- {expected} >/dev/null 2>&1 || RESULT=99; fi",
                '  if [ "$RESULT" -eq 0 ]; then event "$STEP_INDEX" success "$STEP_NAME completed"; log "Step completed: $STEP_NAME"; break; fi',
                '  event "$STEP_INDEX" failed "$STEP_NAME failed with status $RESULT"',
                '  log "Step failed: $STEP_NAME (status $RESULT)"',
            ]
        )
        script.append("  :")

        if step["onfail"] == "continue":
            script.extend(["  FAILED=1", "  break"])
        elif step["onfail"] == "retry":
            script.extend(
                [
                    '  if [ "$ATTEMPT" -eq 0 ]; then ATTEMPT=1; log "Retrying step: $STEP_NAME"; continue; fi',
                    '  write_state waiting_failed "$STEP_INDEX" "$RESULT"',
                    '  log "Waiting for operator: retry, skip, or abort $STEP_NAME"',
                    "  SKIP_STEP=0",
                    "  while :; do",
                    "    if take_control; then",
                    '      case "$ACTION" in',
                    "        retry) break ;;",
                    '        skip) event "$STEP_INDEX" skipped "$STEP_NAME skipped by operator"; SKIP_STEP=1; break ;;',
                    "        pause) pause_waiting waiting_failed || break ;;",
                    "        abort) ABORTED=1; break ;;",
                    "      esac",
                    "    fi",
                    "    sleep 1",
                    "  done",
                    '  [ "$SKIP_STEP" -eq 1 ] && break',
                    '  [ "$ABORTED" -eq 1 ] && break',
                ]
            )
        else:
            script.extend(
                [
                    '  write_state waiting_failed "$STEP_INDEX" "$RESULT"',
                    '  log "Waiting for operator: retry, skip, or abort $STEP_NAME"',
                    "  SKIP_STEP=0",
                    "  while :; do",
                    "    if take_control; then",
                    '      case "$ACTION" in',
                    "        retry) break ;;",
                    '        skip) event "$STEP_INDEX" skipped "$STEP_NAME skipped by operator"; SKIP_STEP=1; break ;;',
                    "        pause) pause_waiting waiting_failed || break ;;",
                    "        abort) ABORTED=1; break ;;",
                    "      esac",
                    "    fi",
                    "    sleep 1",
                    "  done",
                    '  [ "$SKIP_STEP" -eq 1 ] && break',
                    '  [ "$ABORTED" -eq 1 ] && break',
                ]
            )
        script.extend(
            [
                "done",
                'if [ "$ABORTED" -eq 1 ]; then break; fi',
                'if [ "${SKIP_STEP:-0}" -eq 1 ]; then continue; fi',
            ]
        )

    script.extend(
        [
            'if [ -n "$SHELL_WORKER_PID" ]; then stop_shell_worker; fi',
            'if [ "$ABORTED" -eq 1 ]; then write_state aborted -1 0; log "Run aborted by operator"; exit 2; fi',
            'if [ "$FAILED" -eq 1 ]; then write_state failed -1 1; log "Run completed with failed steps"; exit 1; fi',
            'write_state done -1 0',
            'log "Run completed successfully"',
            "exit 0",
        ]
    )
    return "\n".join(script) + "\n"


def _exec(client, command, timeout=15):
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    channel = stdout.channel
    try:
        output = stdout.read()
        error = stderr.read()
        status = channel.recv_exit_status()
        if status:
            raise RuntimeError(
                error.decode("utf-8", errors="replace").strip()
                or f"Remote COB command failed with exit status {status}."
            )
        return output
    finally:
        for stream in (stdin, stdout, stderr):
            stream.close()
        channel.close()


def _remote_home(client):
    home = _exec(client, 'printf "%s" "$HOME"').decode("utf-8", errors="replace").strip()
    if not home.startswith("/") or any(character in home for character in "\r\n\x00"):
        raise RuntimeError("Could not determine a safe absolute COB home directory.")
    return home.rstrip("/")


def launch_remote_run(client, run_id, steps, sudo_password=""):
    run_id = str(run_id).replace("-", "")
    directory = f"{_remote_home(client)}/{REMOTE_RUNS_DIRECTORY}/{run_id}"
    quoted_directory = shlex.quote(directory)
    _exec(
        client,
        f"mkdir -p {quoted_directory} && "
        f"chmod 700 {shlex.quote(directory.rsplit('/', 1)[0].rsplit('/', 1)[0])} "
        f"{shlex.quote(directory.rsplit('/', 1)[0])} {quoted_directory}",
    )
    sudo_password_file = ""
    if sudo_password:
        sudo_directory = f"/dev/shm/vfm-cob-{run_id}"
        _exec(client, f"mkdir -p {shlex.quote(sudo_directory)} && chmod 700 {shlex.quote(sudo_directory)}")
        sudo_password_file = f"{sudo_directory}/password"

    try:
        sftp = client.open_sftp()
        try:
            with sftp.file(f"{directory}/runner.sh", "w") as remote_script:
                remote_script.write(build_runner_script(run_id, steps, sudo_password_file).encode("utf-8"))
            sftp.chmod(f"{directory}/runner.sh", 0o700)
            if sudo_password_file:
                with sftp.file(sudo_password_file, "w") as remote_password:
                    remote_password.write((sudo_password + "\n").encode("utf-8"))
                sftp.chmod(sudo_password_file, 0o600)
        finally:
            sftp.close()

        launch = (
            f"nohup setsid bash {shlex.quote(directory + '/runner.sh')} "
            f"</dev/null >> {shlex.quote(directory + '/launcher.log')} 2>&1 & "
            "printf 'STARTED:%s\\n' \"$!\""
        )
        result = _exec(client, launch).decode("utf-8", errors="replace").strip()
        if not result.startswith("STARTED:"):
            raise RuntimeError("The COB runner did not confirm that it started.")
    except Exception:
        if sudo_password_file:
            try:
                _exec(client, f"rm -f -- {shlex.quote(sudo_password_file)}; rmdir -- {shlex.quote(sudo_directory)} 2>/dev/null || true")
            except Exception:
                logger.exception("Could not remove the temporary sudo secret for COB run %s", run_id)
        raise
    return directory


def read_remote_state(client, run_id):
    directory = _remote_directory(run_id)
    command = (
        f"dir={directory}; "
        "state=$(cat \"$dir/state\" 2>/dev/null || printf 'starting|-1|0'); "
        "pid=$(cat \"$dir/pid\" 2>/dev/null || true); "
        "alive=no; "
        f"if [ -n \"$pid\" ] && {{ "
        f"(kill -0 \"$pid\" 2>/dev/null && ps -p \"$pid\" -o args= 2>/dev/null | grep -F {shlex.quote(str(run_id).replace('-', ''))} >/dev/null) "
        f"|| kill -0 -- -\"$pid\" 2>/dev/null; "
        "}; "
        "then alive=yes; fi; "
        "printf '%s\\n%s\\n' \"$state\" \"$alive\""
    )
    output = _exec(client, command).decode("utf-8", errors="replace").splitlines()
    state = output[0].split("|") if output else ["starting", "-1", "0"]
    while len(state) < 3:
        state.append("0")
    return {
        "status": state[0],
        "step": int(state[1]) if state[1].lstrip("-").isdigit() else -1,
        "code": int(state[2]) if state[2].lstrip("-").isdigit() else 0,
        "alive": len(output) > 1 and output[1] == "yes",
    }


def read_remote_snapshot(client, run_id, output_offset, event_offset):
    for offset in (output_offset, event_offset):
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("Invalid COB log offset.")
    directory = _remote_directory(run_id)
    output_command = (
        f"if [ -f \"$dir/output.log\" ]; then "
        f"tail -c +{output_offset + 1} \"$dir/output.log\" | "
        f"head -c {_MAX_REMOTE_CHUNK} | base64 | tr -d '\\n'; fi"
    )
    event_command = (
        f"if [ -f \"$dir/events.log\" ]; then "
        f"tail -c +{event_offset + 1} \"$dir/events.log\" | "
        f"head -c {_MAX_REMOTE_CHUNK} | base64 | tr -d '\\n'; fi"
    )
    state_command = (
        "state=$(cat \"$dir/state\" 2>/dev/null || printf 'starting|-1|0'); "
        "pid=$(cat \"$dir/pid\" 2>/dev/null || true); "
        "alive=no; "
        f"if [ -n \"$pid\" ] && {{ "
        f"(kill -0 \"$pid\" 2>/dev/null && ps -p \"$pid\" -o args= 2>/dev/null | grep -F {shlex.quote(str(run_id).replace('-', ''))} >/dev/null) "
        f"|| kill -0 -- -\"$pid\" 2>/dev/null; "
        "}; then alive=yes; fi; "
        "printf '%s\\n%s\\n%s\\n%s\\n' "
        f"\"$({output_command})\" "
        f"\"$({event_command})\" \"$state\" \"$alive\""
    )
    output = _exec(client, f"dir={directory}; {state_command}").decode(
        "utf-8",
        errors="replace",
    ).splitlines()
    output += [""] * (4 - len(output))
    state = output[2].split("|")
    while len(state) < 3:
        state.append("0")
    return {
        "output": base64.b64decode(output[0]) if output[0] else b"",
        "events": base64.b64decode(output[1]) if output[1] else b"",
        "state": {
            "status": state[0],
            "step": int(state[1]) if state[1].lstrip("-").isdigit() else -1,
            "code": int(state[2]) if state[2].lstrip("-").isdigit() else 0,
            "alive": output[3] == "yes",
        },
    }


def read_remote_file(client, run_id, filename, offset):
    if filename not in {"output.log", "events.log"}:
        raise ValueError("Invalid COB run log name.")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("Invalid COB log offset.")
    directory = _remote_directory(run_id)
    command = (
        f"dir={directory}; "
        f"if [ -f \"$dir/{filename}\" ]; then "
        f"tail -c +{offset + 1} \"$dir/{filename}\" | head -c {_MAX_REMOTE_CHUNK}; fi"
    )
    return _exec(client, command)


def write_remote_control(client, run_id, action):
    if action not in {"pause", "resume", "abort", "confirm", "retry", "skip"}:
        raise ValueError("Unsupported COB control action.")
    directory = _remote_directory(run_id)
    command = (
        f"dir={directory}; "
        f"printf '%s\\n' {shlex.quote(action)} > \"$dir/control.tmp\" && "
        "mv \"$dir/control.tmp\" \"$dir/control\""
    )
    _exec(client, command)


def remove_remote_run(client, run_id):
    directory = _remote_directory(run_id)
    _exec(client, f"rm -rf -- {directory}")
