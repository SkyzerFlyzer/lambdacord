"""LINT checks scenario environment names against module Terraform."""
import json
from functools import lru_cache
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'tests/scenarios'), str(ROOT / 'scripts/lib')]


@lru_cache(maxsize=256)
def hcl_code(text, keep_strings=False):
    result = list(text)
    i = 0
    def mask(start, end):
        for index in range(start, end):
            if text[index] != '\n':
                result[index] = ' '
    while i < len(text):
        if text[i] == '"':
            start = i
            i += 1
            while i < len(text):
                if text[i] == '\\':
                    i += 2
                elif text[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
            if not keep_strings and not re.match(r'[ \t]*=(?!=)', text[i:]):
                mask(start, i)
        elif text[i] == '#' or text.startswith('//', i):
            end = text.find('\n', i)
            end = len(text) if end < 0 else end
            mask(i, end)
            i = end
        elif text.startswith('/*', i):
            end = text.find('*/', i + 2)
            end = len(text) if end < 0 else end + 2
            mask(i, end)
            i = end
        else:
            i += 1
    return ''.join(result)


def expression(text, name):
    code = hcl_code(text)
    match = re.search(r'\b' + re.escape(name) + r'[ \t]*=(?!=)', code)
    if not match:
        return ''
    start = match.end()
    while start < len(text) and text[start] in ' \t':
        start += 1
    if code.startswith('merge(', start):
        start += len('merge')
    opening = code[start:start + 1]
    if opening not in ('{', '('):
        end = code.find('\n', start)
        return text[start:] if end < 0 else text[start:end]
    closing = '}' if opening == '{' else ')'
    depth = 0
    for end in range(start, len(code)):
        depth += (code[end] == opening) - (code[end] == closing)
        if not depth:
            return text[start:end + 1]
    raise ValueError(f'unclosed Terraform expression for {name}')


def names(expr, terraform, visited=()):
    code = hcl_code(expr)
    brace_depth = []
    bracket_depth = []
    braces = brackets = 0
    for char in code:
        brace_depth.append(braces)
        bracket_depth.append(brackets)
        braces += (char == '{') - (char == '}')
        brackets += (char == '[') - (char == ']')
    result = {match[1] for match in re.finditer(
        r'(?<![A-Za-z0-9_])"?([A-Z][A-Z0-9_]+)"?[ \t]*=(?!=)', code)
        if brace_depth[match.start()] == 1 and bracket_depth[match.start()] == 0}
    for match in re.finditer(r'local\.([a-z_]+_env)\b', code):
        name = match[1]
        if brace_depth[match.start()] == 0 and bracket_depth[match.start()] == 0 and name not in visited:
            result |= names(expression(terraform, name), terraform, (*visited, name))
    return result


def deployed_env(terraform, function):
    functions = expression(terraform, 'command_functions')
    functions_code = hcl_code(functions)
    match = re.search(re.escape('"' + function + '"') + r'\s*=\s*\{', functions_code)
    if not match:
        for candidate in re.finditer(r'\(local\.([a-z_]+)\)\s*=\s*\{', functions_code):
            if expression(terraform, candidate[1]).strip().strip('"') == function:
                match = candidate
                break
    oauth = expression(terraform, 'oauth_functions')
    if match:
        entry = expression('entry = ' + functions[match.end() - 1:], 'entry')
        env = expression(entry, 'environment')
    elif re.search(re.escape('"' + function + '"') + r'\s*=\s*\{', hcl_code(oauth)):
        env = expression(terraform, 'oauth_env')
    else:
        if functions:
            raise AssertionError(f'{function}: Lambda is missing from Terraform function maps')
        env = expression(terraform, 'common_env')
    result = names(env, terraform)
    owner = 'command_functions' if match else ('oauth_functions' if re.search(re.escape('"' + function + '"') + r'\s*=\s*\{', hcl_code(oauth)) else 'all_functions')
    resource = ''
    for block in re.finditer(r'resource\s+"aws_lambda_function"\s+"[^"]+"\s*\{', hcl_code(terraform, keep_strings=True)):
        candidate = expression('entry = ' + terraform[block.end() - 1:], 'entry')
        if re.search(r'for_each\s*=\s*local\.' + owner + r'\b', hcl_code(candidate)):
            resource = candidate
            break
    if not resource:
        raise AssertionError(f'{function}: no aws_lambda_function resource iterates local.{owner}')
    variables = expression(resource, 'variables')
    variables_code = hcl_code(variables)
    shared = list(variables)
    handled = set()
    conditional = r'each\.key\s*==\s*"([^"]+)"\s*\?\s*\{'
    for condition in re.finditer(conditional, variables):
        start = condition.start()
        prefix = variables_code[:start]
        if (variables_code[start:start + len('each.key')] != 'each.key'
                or prefix.count('{') != prefix.count('}')
                or prefix.count('[') != prefix.count(']')):
            continue
        first_start = condition.end() - 1
        first = expression('entry = ' + variables[first_start:], 'entry')
        position = first_start + len(first)
        while position < len(variables_code) and variables_code[position].isspace():
            position += 1
        if position >= len(variables_code) or variables_code[position] != ':':
            raise AssertionError(f'{function}: unsupported conditional Terraform environment')
        position += 1
        while position < len(variables_code) and variables_code[position].isspace():
            position += 1
        if position >= len(variables_code) or variables_code[position] != '{':
            raise AssertionError(f'{function}: unsupported conditional Terraform environment')
        second = expression('entry = ' + variables[position:], 'entry')
        end = position + len(second)
        result.update(names(first if condition[1] == function else second, terraform))
        shared[start:end] = ' ' * (end - start)
        handled.add(start)
    for comparison in re.finditer(r'each\.key\s*(?:==|!=)', variables_code):
        prefix = variables_code[:comparison.start()]
        if (prefix.count('{') == prefix.count('}') and prefix.count('[') == prefix.count(']')
                and comparison.start() not in handled):
            raise AssertionError(f'{function}: unsupported conditional Terraform environment')
    shared_code = ''.join(shared).replace('local.group_secret_env', 'local.group_secret_reference')
    result.update(names(shared_code, terraform))
    roles = hcl_code(terraform, keep_strings=True)
    terraform_code = hcl_code(terraform)
    for group in re.finditer(r'functions\s*=\s*\[([^]]*)\]\s*\n\s*secrets\s*=\s*\[([^]]*)\]', roles):
        if (terraform_code[group.start():group.start() + len('functions')] == 'functions'
                and 'local.group_secret_env' in variables_code and f'"{function}"' in group[1]
                and re.search(r'"[^"]+"', group[2])):
            result.add('SECRET_BUNDLE_PARAM')
    return result


def lambda_resource(owner):
    return f'\nresource "aws_lambda_function" "worker" {{\n  for_each = local.{owner}\n}}\n'


def missing_env(env, terraform, function):
    supplied = set(env.get('common', {})) | set(env.get('lambdas', {}).get(function, {}))
    return supplied - deployed_env(terraform, function)


def test_module_scenario_environment_matches_terraform():
    paths = list(ROOT.glob('modules/*/tests/scenarios/env.json'))
    if not paths:
        pytest.skip('no installed modules with scenario environments')
    for path in paths:
        module = path.parents[2]
        terraform = '\n'.join(file.read_text() for file in sorted((module / 'terraform').glob('*.tf')))
        manifest = json.loads((module / 'module.manifest.json').read_text())
        env = json.loads(path.read_text())
        from lib.scenario import module_lambda_name
        functions = [module_lambda_name(module / function) for function in manifest.get('lambdas', [])]
        assert not set(env.get('lambdas', {})) - set(functions), f'{path}: unknown Lambda environment'
        for name in functions:
            assert not missing_env(env, terraform, name), f'{path}: {name}: {missing_env(env, terraform, name)}'


def test_another_lambda_environment_does_not_authorize_a_key():
    terraform = '''common_env = { SHARED = 1 }
command_functions = {
  "first" = { environment = merge(local.common_env, { FIRST_ONLY_BASE_URL = 1 }) }
  "second" = { environment = local.common_env }
}''' + lambda_resource('command_functions')
    env = {'lambdas': {'second': {'FIRST_ONLY_BASE_URL': 'x'}}}
    assert missing_env(env, terraform, 'second') == {'FIRST_ONLY_BASE_URL'}


def test_unrelated_terraform_assignment_is_rejected():
    terraform = 'OTHER = 1\ncommon_env = { PRESENT = 1 }' + lambda_resource('all_functions')
    assert missing_env({'common': {'OTHER': 'x'}}, terraform, 'worker') == {'OTHER'}


def invalid_overrides(values, deployed, terraform):
    result = set()
    for key in values:
        if key in deployed or re.fullmatch(r'AWS_.*_ENDPOINT|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_SESSION_TOKEN|AWS_LAMBDA_FUNCTION_NAME', key):
            continue
        if key.endswith('_BASE_URL') and not re.search(r'(?<![A-Za-z0-9_])"?' + re.escape(key) + r'"?[ \t]*=(?!=)', hcl_code(terraform)):
            continue
        result.add(key)
    return result


def selected_environment(data, game_key, expand_key):
    layers = [data.get('env', {}), data.get('env_by_game', {}).get(game_key, {})]
    return [{expand_key(key): value for key, value in layer.items()} for layer in layers]


def forwarded_targets(rule, catalog, scenario, expand_game):
    for spec in rule.get('responses', [rule]):
        if not spec.get('forward'):
            continue
        if 'target' in spec:
            name = expand_game(spec['target'])
            assert name in catalog.lambdas, f'{scenario.name}: unknown forwarded Lambda {name}'
            yield name, spec
            continue
        pattern = re.compile(expand_game(rule['path']))
        targets = [name for name in catalog.lambdas
                   if pattern.search(f'/2015-03-31/functions/{name}/invocations')]
        assert targets, f'{scenario.name}: forwarded route matches no deployed Lambda'
        for name in targets:
            yield name, spec


def test_scenario_and_forwarded_environment_matches_each_lambda():
    if not list(ROOT.glob('modules/*/module.manifest.json')):
        pytest.skip('no installed modules with scenario environments')
    from lib.scenario import Catalog, expand, game_lookup
    catalog = Catalog()
    terraform = {}
    for manifest in ROOT.glob('modules/*/module.manifest.json'):
        module = manifest.parent
        terraform[module.name] = '\n'.join(path.read_text() for path in sorted((module / 'terraform').glob('*.tf')))
    root_terraform = (path.read_text() for path in sorted((ROOT / 'infra/terraform').glob('*.tf')))
    all_terraform = '\n'.join([*terraform.values(), *root_terraform])
    problems = []
    for scenario in catalog.scenarios:
        game_key = scenario.game.get('game_key', '')
        expand_game = lambda value: expand(value, lambda key: game_lookup(scenario.game, key))
        global_layers = selected_environment(scenario.data, game_key, expand_game)
        def check_layers(name, layers):
            if name not in catalog.lambdas:
                raise AssertionError(f'{scenario.name}: unknown Lambda {name}')
            parts = catalog.lambdas[name].relative_to(ROOT).parts
            if parts[0] != 'modules':
                return
            tf = terraform[parts[1]]
            deployed = deployed_env(tf, name)
            for layer in layers:
                invalid = invalid_overrides(layer, deployed, all_terraform)
                if invalid:
                    problems.append(f'{scenario.name}: {name}: {sorted(invalid)}')
        for step in scenario.data['steps']:
            name = expand_game(step.get('lambda', scenario.data['lambda']))
            check_layers(name, [*global_layers, *selected_environment(step, game_key, expand_game)])
        for rule in scenario.data.get('mocks', []):
            for name, forwarded in forwarded_targets(rule, catalog, scenario, expand_game):
                check_layers(name, [*global_layers, *selected_environment(forwarded, game_key, expand_game)])
    assert not problems, '\n' + '\n'.join(problems)


def test_base_url_exemption_requires_no_terraform_assignment():
    terraform = 'common_env = { DEPLOYED_BASE_URL = 1 }'
    deployed = {'DEPLOYED_BASE_URL'}
    assert invalid_overrides({'DEPLOYED_BASE_URL': 'x'}, set(), terraform) == {'DEPLOYED_BASE_URL'}
    assert invalid_overrides({'DEPLOYED_BASE_URL': 'x'}, set(), '"DEPLOYED_BASE_URL" = 1') == {'DEPLOYED_BASE_URL'}
    assert not invalid_overrides({'LOCAL_BASE_URL': 'x'}, deployed, terraform)


@pytest.mark.parametrize('layer', ['scenario', 'step', 'forward', 'scenario_game', 'step_game', 'forward_game',
                                   'scenario_template', 'step_template', 'forward_template',
                                   'forward_response', 'forward_response_game'])
def test_scenario_guard_rejects_a_different_lambdas_url(tmp_path, monkeypatch, layer):
    from types import SimpleNamespace
    from lib import scenario as scenario_lib
    module = tmp_path / 'modules' / 'demo'
    (module / 'terraform').mkdir(parents=True)
    (module / 'module.manifest.json').write_text('{}')
    (module / 'terraform' / 'main.tf').write_text('''
common_env = { SHARED = 1 }
command_functions = {
  "first" = { environment = merge(local.common_env, { FIRST_ONLY_BASE_URL = 1 }) }
  "second" = { environment = local.common_env }
}''' + lambda_resource('command_functions'))
    bad = {'{{game.bad_key}}' if layer.endswith('_template') else 'FIRST_ONLY_BASE_URL': 'x'}
    data = {'lambda': 'second', 'steps': [{'event': {}}], 'mocks': []}
    scope = layer.removesuffix('_game').removesuffix('_template').removesuffix('_response')
    key = 'env_by_game' if layer.endswith('_game') else 'env'
    value = {'ase': bad} if key == 'env_by_game' else bad
    if scope == 'scenario':
        data[key] = value
    elif scope == 'step':
        data['steps'][0][key] = value
    else:
        data['lambda'] = 'first'
        forward = {'forward': True, key: value}
        data['mocks'] = [{'path': '^/2015-03-31/functions/second/invocations$',
                          **({'responses': [forward]} if 'response' in layer else forward)}]
    item = SimpleNamespace(name='fixture', game={'game_key': 'ase', 'bad_key': 'FIRST_ONLY_BASE_URL'}, data=data)
    fake = SimpleNamespace(lambdas={name: module / 'lambdas' / name for name in ('first', 'second')},
                           scenarios=[item])
    monkeypatch.setattr(scenario_lib, 'Catalog', lambda: fake)
    monkeypatch.setattr(sys.modules[__name__], 'ROOT', tmp_path)
    with pytest.raises(AssertionError, match='second.*FIRST_ONLY_BASE_URL'):
        test_scenario_and_forwarded_environment_matches_each_lambda()


def test_conditional_environment_belongs_only_to_matching_lambda():
    terraform = '''common_env = { SHARED = 1 }
resource "aws_lambda_function" "worker" {
  for_each = local.all_functions
  environment { variables = merge(local.common_env, each.key == "first" ? { SPECIAL_BASE_URL = "x" } : {}) }
}'''
    assert 'SPECIAL_BASE_URL' in deployed_env(terraform, 'first')
    assert invalid_overrides({'SPECIAL_BASE_URL': 'x'}, deployed_env(terraform, 'second'), terraform) == {'SPECIAL_BASE_URL'}


def test_function_map_resolves_local_function_name():
    terraform = '''refresher_name = "refresh-worker"
command_functions = { (local.refresher_name) = { environment = { REFRESH_ONLY = 1 } } }''' + lambda_resource('command_functions')
    assert 'REFRESH_ONLY' in deployed_env(terraform, 'refresh-worker')
    with pytest.raises(AssertionError, match='missing from Terraform'):
        deployed_env(terraform, 'different-worker')


def test_function_does_not_inherit_next_functions_environment():
    terraform = '''command_functions = {
  "first" = {}
  "second" = { environment = { SECOND_ONLY = 1 } }
}
shared_env = { SHARED = 1 }
resource "aws_lambda_function" "worker" {
  for_each = local.command_functions
  environment { variables = merge(local.shared_env, each.value.environment) }
}'''
    assert deployed_env(terraform, 'first') == {'SHARED'}
    assert deployed_env(terraform, 'second') == {'SHARED', 'SECOND_ONLY'}


def test_conditional_false_branch_is_checked_per_lambda():
    terraform = '''common_env = { SHARED = 1 }
resource "aws_lambda_function" "worker" {
  for_each = local.all_functions
  environment { variables = merge(local.common_env, each.key == "first" ? { FIRST = 1 } : { OTHER = 1 }) }
}'''
    assert deployed_env(terraform, 'first') == {'SHARED', 'FIRST'}
    assert deployed_env(terraform, 'second') == {'SHARED', 'OTHER'}


def test_terraform_strings_and_comments_do_not_create_environment_keys():
    terraform = '''common_env = {
  REAL = "FAKE = value } ) FAKE_BASE_URL = x"
  # COMMENT_ONLY = 1 COMMENT_BASE_URL = x
  "QUOTED" = "ok"
  CONFIG = jsonencode({ NESTED_FAKE = 1 })
}
''' + lambda_resource('all_functions')
    assert deployed_env(terraform, 'worker') == {'REAL', 'QUOTED', 'CONFIG'}
    assert invalid_overrides({'FAKE': 'x', 'COMMENT_ONLY': 'x', 'NESTED_FAKE': 'x'}, deployed_env(terraform, 'worker'), terraform) == {'FAKE', 'COMMENT_ONLY', 'NESTED_FAKE'}
    assert not invalid_overrides({'FAKE_BASE_URL': 'x', 'COMMENT_BASE_URL': 'x'}, set(), terraform)


def test_only_roles_with_secrets_receive_the_bundle_parameter():
    terraform = '''common_env = {}
resource "aws_lambda_function" "worker" {
  for_each = local.all_functions
  environment { variables = merge(local.common_env, local.group_secret_env[local.function_group[each.key]]) }
}
role_groups = {
  plain = {
    functions = ["first"]
    secrets = [ # "not-a-secret"
    ]
  }
  private = {
    functions = ["second"]
    secrets = ["token"]
  }
}
'''
    assert 'SECRET_BUNDLE_PARAM' not in deployed_env(terraform, 'first')
    assert 'SECRET_BUNDLE_PARAM' in deployed_env(terraform, 'second')


def test_response_sequence_replaces_the_inline_forward_rule():
    from types import SimpleNamespace
    fake = SimpleNamespace(lambdas={'worker': Path('/tmp/worker')})
    scenario = SimpleNamespace(name='fixture')
    rule = {'path': 'worker', 'forward': True, 'responses': [{'status': 200}]}
    assert list(forwarded_targets(rule, fake, scenario, lambda value: value)) == []


def test_secret_bundle_entry_does_not_deploy_a_plaintext_environment_key():
    terraform = 'secret_specs = { token = { env = "DISCORD_BOT_TOKEN" } }'
    supplied = {'DISCORD_BOT_TOKEN': 'synthetic-token'}
    assert invalid_overrides(supplied, {'SECRET_BUNDLE_PARAM'}, terraform) == {'DISCORD_BOT_TOKEN'}


def test_conditional_environment_ignores_braces_inside_strings():
    terraform = '''common_env = { SHARED = 1 }
resource "aws_lambda_function" "worker" {
  for_each = local.all_functions
  environment { variables = merge(local.common_env, each.key == "first" ? { FIRST = "value }" } : { OTHER = "value {" }) }
}'''
    assert deployed_env(terraform, 'first') == {'SHARED', 'FIRST'}
    assert deployed_env(terraform, 'second') == {'SHARED', 'OTHER'}


def test_missing_owning_resource_is_an_error():
    terraform = '''command_functions = { "worker" = { environment = {} } }
variables = { TEXTUAL_ONLY = "x" }
resource "aws_lambda_function" "other" {
  for_each = local.oauth_functions
  environment { variables = { OTHER_ONLY = "x" } }
}
'''
    with pytest.raises(AssertionError, match='worker: no aws_lambda_function resource iterates local.command_functions'):
        deployed_env(terraform, 'worker')


def test_environment_variables_come_from_owning_resource():
    terraform = '''
command_functions = { "worker" = { environment = {} } }
oauth_functions = { "oauth" = {} }
resource "aws_lambda_function" "oauth" {
  for_each = local.oauth_functions
  environment { variables = { OAUTH_ONLY = "x" } }
}
resource "aws_lambda_function" "worker" {
  for_each = local.command_functions
  environment { variables = { WORKER_ONLY = "x" } }
}
'''
    assert deployed_env(terraform, 'worker') == {'WORKER_ONLY'}
    assert deployed_env(terraform, 'oauth') == {'OAUTH_ONLY'}
