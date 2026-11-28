# SDK command execution against systemd

This suite runs complete generated Python and JavaScript commands against real
systemd in a disposable container. Firmware, architecture, SDK settings and the
recovery binary are fixtures; the Samsung kdbus address is replaced with the
container's bus address. It tests formatted deadlines, ExecStart expansion,
delayed execution, expired protection, unrelated-host refusal, and settlement of
failed forward services. It is not TV firmware or power-cycle qualification.

```sh
docker build -t couchroot-systemd-tests -f tests/systemd/Dockerfile .
docker run -d --name couchroot-systemd-tests --network none --privileged \
  --cgroupns private --tmpfs /run --tmpfs /tmp \
  --mount type=bind,src="$PWD",dst=/src,readonly couchroot-systemd-tests
docker exec -w /src couchroot-systemd-tests \
  python3 -m unittest discover -s tests -p sdk_systemd_test.py
docker rm -f couchroot-systemd-tests
```

Privilege is restricted to this disposable local/CI container. No host devices,
Docker socket, host PID namespace, or host cgroup filesystem are mounted. Runtime
network access is disabled. The opt-in environment flag and PID 1 check prevent
ordinary unit discovery from installing fixtures on the host.
