"""Проверка переноса правок названий провинций при перестройке карты: python tools/test_province_names.py"""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from province_names import carry, merge

with tempfile.TemporaryDirectory() as game:
    os.makedirs(os.path.join(game, 'map_history'))
    json.dump({'1': 'POL-1', '2': 'POL-2', '3': 'GER-9'}, open(os.path.join(game, 'map_history', 'keys_v1.json'), 'w'))
    json.dump({'10': 'POL-1#1', '11': 'POL-2', '12': 'POL-1#2'}, open(os.path.join(game, 'map_history', 'keys_v2.json'), 'w'))
    # версия 1 → 2: POL-1 поделили (id 1 → 10 и 12), GER-9 (id 3) исчезла; 2 → 3: id 10 → 20, 11 → 21
    mig = {'steps': [{'from': 1, 'to': 2, 'fwd': {'1': [10, 0.6], '2': [11, 1.0]}},
                     {'from': 2, 'to': 3, 'fwd': {'10': [20, 1.0], '11': [21, 1.0], '12': [22, 1.0]}}]}
    keys_now = {20: 'POL-1#1x', 21: 'POL-2', 22: 'POL-1#2x'}
    ov = {'POL-1': {'name': 'Позен'}, 'POL-2': {'name': 'Лодзь'}, 'GER-9': {'name': 'Пропала'}, 'POL-1#2': {'names': {'1939': 'Калиш'}}}
    out, moved, lost = carry(ov, keys_now, 3, game, mig)
    assert out == {'POL-2': {'name': 'Лодзь'}, 'POL-1#1x': {'name': 'Позен'}, 'POL-1#2x': {'names': {'1939': 'Калиш'}}}, out
    assert sorted(moved) == [('POL-1', 'POL-1#1x'), ('POL-1#2', 'POL-1#2x')], moved
    assert lost == ['GER-9'], lost

gen = {'K': {'name': 'А', 'region': 'Р', 'names': {'1936': 'А', '1939': 'А'}}}
assert merge(gen, {})['K'] == gen['K']
assert merge(gen, {'K': {'name': 'Б'}})['K']['names'] == {'1936': 'Б', '1939': 'Б'}
assert merge(gen, {'K': {'names': {'1939': 'В'}}})['K'] == {'name': 'А', 'region': 'Р', 'names': {'1936': 'А', '1939': 'В'}}
assert merge(gen, {'K': {'name': 'Б', 'names': {1939: 'В'}}})['K']['names'] == {'1936': 'Б', '1939': 'В'}
print('ok: перенос по цепочке версий, потерянные правки, слияние с правками')
