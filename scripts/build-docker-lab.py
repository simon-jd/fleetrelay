#!/usr/bin/env python3
"""Build local lab images; baseline must be an archived pre-change working tree.

--image-set/--service select the image set per image, as in verify-docker-lab.py. The default Go set builds
fleetrelay-lab-<service>:<variant> from go-service.Dockerfile, plus the baseline Dispatcher from --baseline. The Java
set builds fleetrelay-java-<service>:candidate from java-service.Dockerfile. The baseline Dispatcher exists only for
Go, so --baseline applies only while the Dispatcher image is Go.
"""
import argparse
import subprocess,pathlib,json,concurrent.futures,time
SERVICES=['control-api','stream-gateway','dispatcher','device-sim']
# image set -> (image name prefix, Dockerfile relative to the build context, build log prefix)
IMAGE_SETS={'go':('fleetrelay-lab-','deploy/docker/go-service.Dockerfile','build-'),
            'java':('fleetrelay-java-','deploy/docker/java-service.Dockerfile','build-java-')}


def parse_args(argv=None):
    """Parse and validate the arguments; like the original script, creates --output before checking --baseline."""
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--baseline',type=pathlib.Path,help='archived pre-change working tree (required while the Dispatcher image set is go)')
    parser.add_argument('--output',type=pathlib.Path,default=pathlib.Path('/tmp/fleetrelay-docker-lab'))
    parser.add_argument('--image-set',choices=sorted(IMAGE_SETS),default='go',help='image set for every service')
    parser.add_argument('--service',action='append',default=[],metavar='SERVICE=SET',help='per-image override, e.g. stream-gateway=java; repeatable')
    parser.add_argument('--only',choices=SERVICES,help='build only this candidate; do not require --baseline')
    args=parser.parse_args(argv)
    args.sets={service:args.image_set for service in SERVICES}
    for item in args.service:
        service,_,image_set=item.partition('=')
        if service not in SERVICES or image_set not in IMAGE_SETS:
            parser.error(f'--service expects one of {SERVICES}=go|java, got {item!r}')
        args.sets[service]=image_set
    if args.only and args.baseline is not None:
        parser.error('--only builds one candidate and does not take --baseline')
    if not args.only:
        if args.sets['dispatcher']=='go':
            if args.baseline is None:
                parser.error('the following arguments are required: --baseline')
        elif args.baseline is not None:
            parser.error('--baseline builds the Go baseline Dispatcher; it does not apply to a java Dispatcher image')
    args.output.resolve().mkdir(parents=True,exist_ok=True)
    if args.baseline is not None and not (args.baseline.resolve()/'cmd/dispatcher/outbox.go').is_file():
        parser.error('baseline must contain the pre-optimization Dispatcher working tree')
    return args


def plan(args):
    """(service, variant, image set) jobs in build order: the Go baseline Dispatcher first, then every candidate."""
    if args.only:
        return [(args.only,'candidate',args.sets[args.only])]
    baseline=[('dispatcher','baseline','go')] if args.sets['dispatcher']=='go' else []
    return baseline+[(s,'candidate',args.sets[s]) for s in SERVICES]


def build_command(service,variant,image_set,root,baseline,out):
    """(docker build command, image, log path) for one job."""
    prefix,dockerfile,log_prefix=IMAGE_SETS[image_set]
    context=baseline if variant=='baseline' else root;image=prefix+service+':'+variant
    cmd=['docker','build','--progress=plain','-f',str(context/dockerfile),'--build-arg','SERVICE='+service,'-t',image,str(context)]
    return cmd,image,out/(log_prefix+service+'-'+variant+'.log')


def build(cmd,image,path,service,variant):
    start=time.monotonic()
    with path.open('w') as f:r=subprocess.run(cmd,stdout=f,stderr=subprocess.STDOUT)
    result={'service':service,'variant':variant,'image':image,'command':cmd,'exit_code':r.returncode,'elapsed_seconds':time.monotonic()-start,'log':str(path)}
    if not r.returncode:result['inspect']=json.loads(subprocess.check_output(['docker','image','inspect',image]))[0]
    else:print(path.read_text()[-3500:],flush=True)
    print(service,variant,'exit',r.returncode,flush=True);return result


def main(argv=None):
    args=parse_args(argv)
    out=args.output.resolve();root=pathlib.Path(__file__).resolve().parents[1]
    baseline=args.baseline.resolve() if args.baseline is not None else None
    def job(spec):
        service,variant,image_set=spec
        return build(*build_command(service,variant,image_set,root,baseline,out),service,variant)
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:results=list(pool.map(job,plan(args)))
    (out/'image-builds.json').write_text(json.dumps(results,indent=2));assert all(r['exit_code']==0 for r in results)


if __name__=='__main__':main()
