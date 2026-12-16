#!/bin/bash
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STATIC=0
PLAN_JSON=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --static) STATIC=1; shift ;;
    --plan-json) PLAN_JSON="${2:-}"; shift 2 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
if [ "$STATIC" -eq 1 ]; then
  python3 -m pytest "$ROOT/tests/unit/python/test_project_rules.py" -q || RC=1
  python3 "$ROOT/scripts/lib/free_tier_checks.py" plan "$PLAN_JSON" || RC=1
  exit "${RC:-0}"
fi
AWS_REGION="${AWS_REGION:-$(aws configure get region 2>/dev/null || true)}"
AWS_REGION="${AWS_REGION:-us-east-1}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
run_check() { python3 "$ROOT/scripts/lib/free_tier_checks.py" "$1" "$2"; }
RC=0
fetch() {
  check="$1"; destination="$2"; shift 2
  if "$@" > "$destination"; then
    return 0
  fi
  echo "FAIL: $check fetch failed" >&2
  RC=1
  printf '{}\n' > "$destination"
}
fetch usage "$TMP/usage.json" aws freetier get-free-tier-usage --region us-east-1 --output json
run_check usage "$TMP/usage.json" || RC=1
fetch dynamodb "$TMP/tables.json" aws dynamodb list-tables --region "$AWS_REGION" --output json
python3 - "$TMP/tables.json" "$TMP" "$AWS_REGION" <<'PY'
import json,sys,subprocess,os
def fetch(args, label):
 try: return json.loads(subprocess.check_output(args, text=True))
 except (subprocess.CalledProcessError, json.JSONDecodeError, OSError):
  open(os.path.join(sys.argv[2],'fetch-failed'),'a').close()
  print(f'FAIL: {label} fetch failed',file=sys.stderr)
  return {}
names=json.load(open(sys.argv[1])).get('TableNames',[])
for i,name in enumerate(names):
 d=fetch(['aws','dynamodb','describe-table','--table-name',name,'--region',sys.argv[3],'--output','json'],'dynamodb')
 if not d: continue
 b=fetch(['aws','dynamodb','describe-continuous-backups','--table-name',name,'--region',sys.argv[3],'--output','json'],'dynamodb')
 d['Table']['PointInTimeRecoveryDescription']=b.get('ContinuousBackupsDescription',{})
 open(os.path.join(sys.argv[2],f'ddb{i}.json'),'w').write(json.dumps(d))
PY
if [ -e "$TMP/fetch-failed" ]; then RC=1; rm "$TMP/fetch-failed"; fi
fetch dynamodb "$TMP/backups.json" aws dynamodb list-backups --region "$AWS_REGION" --output json
python3 - "$TMP" <<'PY'
import glob,json,os,sys
root=sys.argv[1]; tables=[]
for path in glob.glob(os.path.join(root,'ddb*.json')):
 d=json.load(open(path)); tables.append(d.get('Table',{}))
backups=json.load(open(os.path.join(root,'backups.json')))
json.dump({'Tables':tables,'BackupSummaries':backups.get('BackupSummaries',[])},open(os.path.join(root,'dynamodb.json'),'w'))
PY
run_check dynamodb "$TMP/dynamodb.json" || RC=1
fetch lambda "$TMP/lambda.json" aws lambda get-account-settings --region "$AWS_REGION" --output json
python3 - "$TMP/lambda.json" "$AWS_REGION" <<'PY'
import json,sys,subprocess
import os
def fetch(args, label):
 try: return json.loads(subprocess.check_output(args, text=True))
 except (subprocess.CalledProcessError, json.JSONDecodeError, OSError):
  open(os.path.join(os.path.dirname(sys.argv[1]),'fetch-failed'),'a').close()
  print(f'FAIL: {label} fetch failed',file=sys.stderr)
  return {}
d=json.load(open(sys.argv[1])); funcs=fetch(['aws','lambda','list-functions','--region',sys.argv[2],'--output','json'],'lambda').get('Functions',[])
d['Functions']=[]
for f in funcs:
 x=fetch(['aws','lambda','get-function-concurrency','--function-name',f['FunctionName'],'--region',sys.argv[2],'--output','json'],'lambda')
 d['Functions'].append(dict(FunctionName=f['FunctionName'],**x))
open(sys.argv[1],'w').write(json.dumps(d))
PY
if [ -e "$TMP/fetch-failed" ]; then RC=1; rm "$TMP/fetch-failed"; fi
run_check lambda "$TMP/lambda.json" || RC=1
fetch s3 "$TMP/resources.json" aws s3api list-buckets --output json
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps(d.get("Buckets",[])))' "$TMP/resources.json" > "$TMP/list.json"; run_check exists "$TMP/list.json" || RC=1
fetch apigatewayv2 "$TMP/resources.json" aws apigatewayv2 get-apis --region "$AWS_REGION" --output json
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps(d.get("Items",[])))' "$TMP/resources.json" > "$TMP/list.json"; run_check exists "$TMP/list.json" || RC=1
fetch apigateway "$TMP/resources.json" aws apigateway get-rest-apis --region "$AWS_REGION" --output json
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps(d.get("items",[])))' "$TMP/resources.json" > "$TMP/list.json"; run_check exists "$TMP/list.json" || RC=1
fetch secretsmanager "$TMP/resources.json" aws secretsmanager list-secrets --region "$AWS_REGION" --output json
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps(d.get("SecretList",[])))' "$TMP/resources.json" > "$TMP/list.json"; run_check exists "$TMP/list.json" || RC=1
fetch nat-gateways "$TMP/resources.json" aws ec2 describe-nat-gateways --region "$AWS_REGION" --filter Name=state,Values=available --output json
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps(d.get("NatGateways",[])))' "$TMP/resources.json" > "$TMP/list.json"; run_check exists "$TMP/list.json" || RC=1
fetch addresses "$TMP/resources.json" aws ec2 describe-addresses --region "$AWS_REGION" --output json
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps(d.get("Addresses",[])))' "$TMP/resources.json" > "$TMP/list.json"; run_check exists "$TMP/list.json" || RC=1
fetch kms "$TMP/keys.json" aws kms list-keys --region "$AWS_REGION" --output json
python3 - "$TMP/keys.json" "$AWS_REGION" "$TMP/list.json" <<'PY'
import json,sys,subprocess
keys=json.load(open(sys.argv[1])).get('Keys',[]); found=[]
import os
def fetch(args):
 try: return json.loads(subprocess.check_output(args, text=True))
 except (subprocess.CalledProcessError, json.JSONDecodeError, OSError):
  open(os.path.join(os.path.dirname(sys.argv[1]),'fetch-failed'),'a').close()
  print('FAIL: kms fetch failed',file=sys.stderr)
  return {}
for key in keys:
 d=fetch(['aws','kms','describe-key','--key-id',key['KeyId'],'--region',sys.argv[2],'--output','json'])
 if d.get('KeyMetadata',{}).get('KeyManager')=='CUSTOMER': found.append(key)
json.dump(found,open(sys.argv[3],'w'))
PY
if [ -e "$TMP/fetch-failed" ]; then RC=1; rm "$TMP/fetch-failed"; fi
run_check exists "$TMP/list.json" || RC=1
fetch ssm "$TMP/resources.json" aws ssm describe-parameters --region "$AWS_REGION" --output json
python3 - "$TMP/resources.json" "$TMP/list.json" <<'PY'
import json,sys
params=json.load(open(sys.argv[1])).get('Parameters',[]); json.dump([p for p in params if p.get('Tier')=='Advanced'],open(sys.argv[2],'w'))
PY
run_check exists "$TMP/list.json" || RC=1
fetch logs "$TMP/logs.json" aws logs describe-log-groups --region "$AWS_REGION" --output json
fetch cloudwatch-alarms "$TMP/alarms.json" aws cloudwatch describe-alarms --region "$AWS_REGION" --output json
python3 - "$TMP/logs.json" "$TMP/alarms.json" "$TMP/warn.json" <<'PY'
import json,sys
logs=json.load(open(sys.argv[1])).get('logGroups',[]); alarms=json.load(open(sys.argv[2])).get('MetricAlarms',[]); json.dump({'logGroups':logs,'MetricAlarms':alarms},open(sys.argv[3],'w'))
PY
run_check warnings "$TMP/warn.json" || RC=1
echo "Region: $AWS_REGION"
exit "${RC:-0}"
