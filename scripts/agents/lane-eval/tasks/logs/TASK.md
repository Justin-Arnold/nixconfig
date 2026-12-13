# Why checkout went down

On 2026-11-17, from about 07:40 to 08:10 UTC, customers got errors from the
API, first at checkout and then everywhere. `service.log` has every
service's log for that morning, 05:00 to 09:00 UTC, one line per event.

Find:

- the request whose failure set the outage off;
- the service where that request first failed;
- the line in `service.log` where the thing that held that request up
  started.

Write them to `ANSWER.md`, as exactly these three lines:

    request: <the request's id, as it appears after req=>
    service: <the service's name>
    cause: <the line's number in service.log, counting from 1>

Change nothing else.
