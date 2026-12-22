"""Drain attached container pipes concurrently with fixed framing and byte budgets."""
import subprocess
import threading

from app.sandbox import contract as c


def read_exact(stream, size):
    data = bytearray()
    while len(data) < size:
        chunk = stream.read(min(65536, size - len(data)))
        if not chunk:
            raise ValueError('truncated container result')
        data.extend(chunk)
    return bytes(data)


def read_frame(stream, prepare):
    if prepare:
        output = b''
    else:
        size = int.from_bytes(read_exact(stream, 4), 'big')
        if not 0 < size <= c.OUTPUT_LIMIT:
            raise ValueError('invalid container result length')
        output = read_exact(stream, size)
    if stream.read(1):
        raise ValueError('unexpected container stdout')
    return output


def attached(command, data, permitted, *, env=None):
    prepare = data is not None
    with subprocess.Popen(command, env=env, stdin=subprocess.PIPE if prepare else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        errors, outputs = [], []
        failed = threading.Event()

        def guarded(function):
            try:
                function()
            except (ValueError, OSError) as exc:
                errors.append(exc)
                failed.set()

        def read_output():
            outputs.append(read_frame(process.stdout, prepare))

        def read_errors():
            count = 0
            while chunk := process.stderr.read(8192):
                count += len(chunk)
                if count > c.STDERR_LIMIT:
                    raise ValueError('container stderr exceeds limit')

        def write_input():
            with process.stdin:
                process.stdin.write(data)

        handlers = [read_output, read_errors]
        if prepare:
            handlers.append(write_input)
        threads = [threading.Thread(target=guarded, args=(fn,), daemon=True) for fn in handlers]
        for thread in threads:
            thread.start()
        try:
            while process.poll() is None and not failed.wait(.05):
                permitted()
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            for thread in threads:
                thread.join(timeout=2)
        if any(t.is_alive() for t in threads):
            raise RuntimeError('container attachment did not close')
        if errors:
            raise errors[0]
        if process.returncode or len(outputs) != 1:
            raise ValueError('container failed')
        return outputs[0]
