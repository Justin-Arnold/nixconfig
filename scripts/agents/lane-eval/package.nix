# lane-eval on workbench, where the evaluator scores the lanes' pull
# requests: the tasks and their checks, without the solutions.
{ lib, runCommand, makeWrapper, python3, nodejs }:
runCommand "lane-eval" { nativeBuildInputs = [ makeWrapper ]; } ''
  share=$out/share/lane-eval
  mkdir -p $share $out/bin
  cp -r ${./tasks} $share/tasks
  cp -r ${./checks} $share/checks
  cp ${./tasks.json} $share/tasks.json
  cp ${./logs_gen.py} $share/logs_gen.py
  cp ${./lane-eval.py} $share/lane-eval.py
  makeWrapper ${lib.getExe python3} $out/bin/lane-eval \
    --add-flags "-I $share/lane-eval.py" \
    --set LANE_EVAL_HOME $share \
    --set LANE_EVAL_NODE ${lib.getExe nodejs}
''
