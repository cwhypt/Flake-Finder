"""Portable flake reports using original CSV columns, without invented stage data."""
from copy import deepcopy
import csv
import html
import json
from pathlib import Path
import shutil

import cv2

from .catalogue import clean_json, records
from .images import read_image, write_image
from .project import checksum


def csv_table(path, rows, fields):
    with Path(path).open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            values={key:clean_json(row.get(key)) for key in fields}
            for key,value in values.items():
                if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@')):
                    values[key]="'"+value
            writer.writerow(values)


def write_json(path, value):
    Path(path).write_text(json.dumps(clean_json(value), ensure_ascii=False, indent=2, allow_nan=False), encoding='utf8')


def thumbnail(image, max_side=600):
    h, w = image.shape[:2]
    factor = min(1., max_side/max(h,w))
    return cv2.resize(image, (max(1,round(w*factor)),max(1,round(h*factor))), interpolation=cv2.INTER_AREA)


def compatibility_tables(project, selected):
    """Emit the original schema. Only observed/computed fields are filled."""
    flakes, terraces, mapping = [], [], []
    next_terrace = 1
    for number, target in enumerate(selected, 1):
        source = project.image(target['source_image_id'])
        candidate = target['screening']
        original = source.get('original_analysis', {})
        original_flake = next((r for r in original.get('flakes', []) if candidate and r['flake_id']==candidate['flake_id']), None)
        x,y,w,h = target['roi']
        row = deepcopy(original_flake) if original_flake else dict(x_px=x+w/2, y_px=y+h/2,
                    target_x_px=x+w/2, target_y_px=y+h/2, bbox_x_px=x, bbox_y_px=y, bbox_w_px=w, bbox_h_px=h,
                    material=project.data.get('sample_info',{}).get(target['sample_group'],{}).get('material'),
                    quality='manual_target_not_segmented')
        row['flake_id'] = number
        if target.get('simulation'):
            row['quality']='synthetic_demo;'+str(row.get('quality',''))
        # Never place local-map coordinates in stage columns.
        row['stage_x_um'], row['stage_y_um'] = None, None
        if original_flake is None:
            scale = source['settings'].get('pixel_um')
            for p in ('x','y','target_x','target_y'):
                row[p+'_um'] = row[p+'_px']*scale if scale else None
            # The target rectangle is a human selection, not a measured mask area.
            row['area_um2'] = None
        terrace_ids = []
        for terrace in original.get('terraces', []):
            if not candidate or terrace['flake_id'] != candidate['flake_id']:
                continue
            t = deepcopy(terrace)
            t.update(flake_id=number, terrace_id=next_terrace, stage_x_um=None, stage_y_um=None)
            terraces.append(t)
            terrace_ids.append(next_terrace)
            mapping.append(dict(table='terraces', row_id=next_terrace, target_id=target['id'], image_id=source['id'],
                                original_id=terrace['terrace_id'], objective=source['settings']['objective'],
                                interpretation='original exploration pipeline; camera layer calibration may be experimental'))
            next_terrace += 1
        row['terrace_ids'] = ';'.join(map(str,terrace_ids)) if terrace_ids else None
        row['n_terraces'] = len(terrace_ids) if terrace_ids else None
        if original_flake and terrace_ids:
            old_ids = [t for t in original.get('terraces',[]) if t['flake_id']==candidate['flake_id']]
            lookup = {old['terrace_id']:new for old,new in zip(old_ids,terrace_ids)}
            row['best_terrace_id'] = lookup.get(original_flake['best_terrace_id'])
        flakes.append(row)
        mapping.append(dict(table='flakes', row_id=number, target_id=target['id'], image_id=source['id'],
                            original_id=original_flake['flake_id'] if original_flake else None,
                            objective=source['settings']['objective'], interpretation='manual stable target; stage coordinates unavailable'))
    return flakes, terraces, mapping


def export(project, output, target_ids=None, data_subdir=''):
    """One folder: the viewer (index.html), the photographs, and the tables (in data_subdir, '' = next to index.html)."""
    from ..pipeline import FlakeSummary, Terrace
    from ..hundred import overlay
    output = Path(output).resolve()
    # No writes into the source project's asset tree or over its source files.
    assets = (project.path.parent/(project.path.stem+'_assets')).resolve()
    if output == project.path.parent.resolve() or output == assets or assets in output.parents:
        raise ValueError('Choose a separate empty export directory, not the project/assets directory')
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError('Export directory must be empty')
    project.validate(verify_assets=True)
    all_rows = records(project)
    if target_ids is not None and (not target_ids or set(target_ids)-{r['id'] for r in all_rows}):
        raise ValueError('Choose existing target IDs to export')
    rows = [r for r in all_rows if target_ids is None or r['id'] in target_ids]
    if not rows:
        raise ValueError('No saved flakes to export')
    output.mkdir(parents=True, exist_ok=True)
    write_json(output/'export-state.json',dict(status='incomplete', schema_version=1))
    (output/'images').mkdir()
    (output/'flakes').mkdir()
    data = output/data_subdir if data_subdir else output
    data.mkdir(exist_ok=True)
    (data/'original_tables').mkdir()
    (output/'maps').mkdir()
    (output/'vendor').mkdir()
    vendor=Path(__file__).resolve().parents[1]/'vendor'
    for name in ('openseadragon.min.js','OPENSEADRAGON_LICENSE.txt'):
        shutil.copyfile(str(vendor/name),str(output/'vendor'/name))
    image_ids = {p['image_id'] for r in rows for p in r['photos']}
    image_rows, files = [], []
    for image_id in sorted(image_ids):
        record = project.image(image_id)
        source = project.asset(record['file'])
        copied = output/'images'/(image_id+source.suffix.lower())
        shutil.copyfile(str(source),str(copied))
        if checksum(copied) != record['sha256']:
            raise ValueError('Copied photograph checksum mismatch')
        rgb = read_image(source)
        thumb_path = output/'images'/(image_id+'-preview.jpg')
        write_image(thumb_path, thumbnail(rgb))
        exported = deepcopy(record)
        # Original capture locations can be private and are not needed to browse.
        for key in ('capture_source','capture_intent'):
            exported.pop(key,None)
        exported['file'] = copied.relative_to(output).as_posix()
        exported['preview'] = thumb_path.relative_to(output).as_posix()
        if record.get('mask_file'):
            mask_source = project.asset(record['mask_file'])
            mask_dest = output/'images'/(image_id+'-coverage.png')
            shutil.copyfile(str(mask_source),str(mask_dest))
            exported['mask_file'] = mask_dest.relative_to(output).as_posix()
        report = record.get('detail_analysis')
        if report:
            marked = output/'images'/(image_id+'-analysis.jpg')
            write_image(marked, overlay(rgb[..., ::-1],report['regions']))
            exported['analysis_image'] = marked.relative_to(output).as_posix()
        original = record.get('original_analysis')
        if original:
            csv_table(data/'original_tables'/(image_id+'_flakes.csv'),original['flakes'],list(FlakeSummary.__dataclass_fields__))
            csv_table(data/'original_tables'/(image_id+'_terraces.csv'),original['terraces'],list(Terrace.__dataclass_fields__))
        image_rows.append(exported)
    image_lookup = {r['id']:r for r in image_rows}
    from .project import Project
    from .localmap import preview,coverage_overlay
    selected_ids={r['id'] for r in rows}
    map_project=Project(project.path,deepcopy(project.data))
    map_project.data['candidates']=[c for c in map_project.data['candidates'] if c['id'] in selected_ids]
    map_project.data.pop('active_capture_target',None)
    for link in map_project.data['links']:
        if link.get('candidate_id') not in selected_ids:
            link['candidate_id']=None
    for component in sorted({r['position']['component_id'] for r in rows if r['position']}):
        result=preview(map_project,component,max_side=1500)
        write_image(output/'maps'/(component+'.png'),result['image'])
        write_image(output/'maps'/(component+'-coverage.png'),coverage_overlay(result))
        write_json(output/'maps'/(component+'.json'),{key:result[key] for key in
                   ('origin_px','scale','tiles','markers','coordinate_system','coverage_stats','component_id')})
        for row in rows:
            if row['position'] and row['position']['component_id']==component:
                row['map_image']='maps/'+component+'.png'
                row['coverage_image']='maps/'+component+'-coverage.png'
    for row in rows:
        folder = output/'flakes'/row['id']
        folder.mkdir()
        source = project.image(row['source_image_id'])
        image = read_image(project.asset(source['file']))
        x,y,w,h = row['roi']
        write_image(folder/'overview.jpg',thumbnail(image[y:y+h,x:x+w]))
        marked = image.copy()
        cv2.rectangle(marked,(x,y),(x+w-1,y+h-1),(0,220,255),3)
        write_image(folder/'context.jpg',thumbnail(marked,1200))
        row['thumbnail'] = (folder/'overview.jpg').relative_to(output).as_posix()
        row['context_image'] = (folder/'context.jpg').relative_to(output).as_posix()
        write_json(folder/'flake.json',dict(target=row, photos=[image_lookup[p['image_id']] for p in row['photos']]))
    flakes,terraces,mapping = compatibility_tables(project,rows)
    csv_table(data/'flakes.csv',flakes,list(FlakeSummary.__dataclass_fields__))
    csv_table(data/'terraces.csv',terraces,list(Terrace.__dataclass_fields__))
    summary_fields = ['id','name','sample_group','simulation','decision','quality','layers','layer_source','layers_verified','clean_um2','score','tier','pending_count','notes']
    csv_table(data/'manual_flakes.csv',rows,summary_fields)
    photo_csv = [dict(target_id=r['id'],**p) for r in rows for p in r['photos']]
    csv_table(data/'photos.csv',photo_csv,['target_id','image_id','name','objective','ownership','quality'])
    # The original's <piece>_retake.csv (scan.retake_rows): the targets still without a good picture, with the reason.  Here: each
    # objective of a flake's checklist that is not 'captured' (missing / retake / pending) and the review of its photographs.
    reasons={'missing':'not photographed','retake':'photo needs retaking','pending':'photo ownership not yet confirmed'}
    todo=[dict(target_id=r['id'],name=r['name'],sample_group=r['sample_group'],objective=item['objective'],retake_reason=reasons.get(item['state'],item['state']))
          for r in rows for item in r['checklist'] if item['state']!='captured']
    csv_table(data/'retake.csv',todo,['target_id','name','sample_group','objective','retake_reason'])
    from . import chipnotes
    for group in sorted({r['sample_group'] for r in rows if r['sample_group']}):          # the original's <chip>_notes.json
        notes = chipnotes.get(project, group)
        if notes:
            safe = ''.join(c if c.isalnum() or c in '._- ' else '_' for c in group).strip() or 'chip'
            write_json(data/(safe+'_notes.json'), notes)
    write_json(data/'table-mapping.json',mapping)
    write_json(output/'catalogue.json',dict(schema_version=1, targets=rows,images=image_rows,
               simulation=bool(project.data.get('simulation')),simulation_warning=project.data.get('simulation_warning'),
               coordinate_system='relative image pixels only; stage coordinates unavailable',
               colour_calibration=deepcopy(project.data.get('colour_calibration',{})),
               objective_calibrations=deepcopy(project.data.get('objective_calibrations',{})),
               target_merges=deepcopy(project.data.get('target_merges',[]))))
    write_html(output/'index.html',rows,image_lookup,(data_subdir+'/') if data_subdir else '')
    write_viewer(output,image_rows,rows)
    (output/'README.txt').write_text('Open index.html offline. Original photographs are copied byte-for-byte.\n'
        'flakes.csv and terraces.csv use the original column schemas, but manual/missing measurements stay blank.\n'
        'stage_x_um/stage_y_um are blank. Map positions belong to independent image-pixel components in catalogue.json.\n'
        'manual_flakes.csv contains 50x clean area, review, notes and unverified layer references.\n'
        'Original per-image pipeline tables, when available, are in %soriginal_tables/.\n' % ((data_subdir+'/') if data_subdir else '') +
        'This is a manual report bundle, not a guaranteed input bundle for the original designer/viewer.\n',encoding='utf8')
    for path in sorted(output.rglob('*')):
        if path.is_file() and path.name not in ('manifest.json','export-state.json'):
            files.append(dict(path=path.relative_to(output).as_posix(),sha256=checksum(path),bytes=path.stat().st_size))
    write_json(output/'manifest.json',dict(schema_version=1,files=files))
    write_json(output/'export-state.json',dict(status='complete', schema_version=1,targets=len(rows),images=len(image_rows)))
    return dict(directory=str(output), targets=len(rows), images=len(image_rows))


def export_run(project, run_dir, chip, target_ids=None, mark_for_designer=False):
    """The same report in the original scan program's run-folder layout (docs/scan_guide.md): run_dir (named
    <name>_run_<n>) / <chip> / index.html, data/ (the tables), 100x/ (the target photographs, named like the original's
    pictures: flakeid.scope.scan.image_name) and the run's empty afm_scans / afm_pgm / flakes_updated folders.

    What this layout does not give: the stage coordinates, the 10x tile mosaic and the targets' stage-based names that the
    scan program records, so the vdW Stack Designer's build from a run may not accept it.  copy_done.json (the marker
    that makes the designer start its build, scan.write_copy_done) is therefore only written when mark_for_designer is
    True, after a first run has been tried in the designer by hand."""
    from ..scope import scan
    run_dir = Path(run_dir).resolve()
    chip_name = scan.safe_name(chip or '')
    if not chip_name:
        raise ValueError('Name the chip (the run folder holds one folder per chip)')
    if run_dir.exists() and (not run_dir.is_dir() or any(run_dir.iterdir())):
        raise ValueError('Export directory must be empty')
    summary = export(project, run_dir/chip_name, target_ids, data_subdir='data')
    rows = [r for r in records(project) if target_ids is None or r['id'] in target_ids]    # (the order export() numbers them in)
    folder = run_dir/chip_name/'100x'
    folder.mkdir()
    written, imports = [], []
    for number, row in enumerate(rows, 1):
        for k, photo in enumerate([p for p in row['photos'] if p.get('objective') == '50x' and p.get('ownership') in ('overview', 'confirmed')], 1):
            record = project.image(photo['image_id'])
            name = scan.image_name(chip_name, '%02d_F%03d' % (number, number), '50x', k)
            write_image(folder/name, read_image(project.asset(record['file'])))
            written.append(name)
            info = project.data.get('sample_info', {}).get(row['sample_group'], {})
            imports.append(dict(flake='%s-f%04d' % (chip_name, number), name=row['name'], picture='100x/'+name, objective=photo['objective'],
                                um_per_px=record['settings'].get('pixel_um'), material=info.get('material'), oxide_nm=info.get('oxide_nm'),
                                layers_reference_unverified=row['layers'], photo_state=photo['ownership']))
    write_designer_import(run_dir/chip_name, imports)
    scan.make_afm_scans(run_dir)
    kept = [(n, r) for n, r in enumerate(rows, 1) if r.get('decision') == 'keep']
    if kept:
        # <run>/kept/kept_flakes.csv: what the original's remeasure job reads (flakeid.scope.remeasure.kept_flakes) for
        # "Kept"; here the flakes the operator marked 保留 (keep) in the catalogue, nothing is kept unasked.
        (run_dir/'kept').mkdir()
        with open(run_dir/'kept'/'kept_flakes.csv', 'w', newline='', encoding='utf-8') as handle:
            writer = csv.writer(handle)
            writer.writerow(['piece', 'flake_number', 'flake'])
            for n, r in kept:
                writer.writerow([chip_name, n, '%s-f%04d' % (chip_name, n)])
    if mark_for_designer:
        scan.write_copy_done(run_dir, [chip_name], rebuild=True)
    summary.update(run_directory=str(run_dir), chip=chip_name, kept_flakes=len(kept), pictures_100x=len(written), designer_marker=bool(mark_for_designer))
    return summary


DESIGNER_IMPORT_NOTE = """vdW Stack Designer: the manual microscope's photographs are not a scan run, so the designer cannot build them as one
(it needs the scan program's tile viewer, per-picture region files and stage positions).  Use its own route for flakes
from any microscope picture: Library > Imported flakes > Import flake.  Choose the picture below (column picture), set its
scale (um_per_px; the designer asks for two points a known distance apart, or an objective's value), draw or auto-find the
outline, enter material and oxide_nm, and the thickness.  layers_reference_unverified is the manual port's own colour-path
estimate (not a measurement): confirm the thickness (AFM, or Estimate thickness from colour in the designer) before using it.
"""


def write_designer_import(chip_folder, imports):
    """designer_import.csv + a note next to the chip's viewer: what to type into the designer's Import flake window."""
    fields = ['flake', 'name', 'picture', 'objective', 'um_per_px', 'material', 'oxide_nm', 'layers_reference_unverified', 'photo_state']
    csv_table(Path(chip_folder)/'designer_import.csv', imports, fields)     # (names are the operator's text: csv_table guards formulas)
    (Path(chip_folder)/'designer_import.txt').write_text(DESIGNER_IMPORT_NOTE, encoding='utf-8')


def write_html(path, rows, images, data_prefix=''):
    cards = []
    esc = lambda s: html.escape(str(s if s is not None else '—'),quote=True)
    labels=dict(keep='保留',review='待复核',reject='拒绝',undecided='未决定',overview='探索图',confirmed='已确认',
                pending='待确认',rejected='已拒绝',accepted='已接受',retake='需重拍',unreviewed='未复核')
    for row in rows:
        photos = []
        for p in row['photos']:
            image = images[p['image_id']]
            analysis = '<a href="%s">分析轮廓</a>' % esc(image['analysis_image']) if image.get('analysis_image') else ''
            photos.append('<figure><a href="viewer.html?image=%s&amp;target=%s"><img loading="lazy" src="%s" alt="%s"></a><figcaption>%s · %s · %s<br><a href="%s">原始文件</a> · %s</figcaption></figure>' %
                          (esc(image['id']),esc(row['id']),esc(image['preview']),esc(p['name']),esc(p['objective']),esc(labels.get(p['ownership'],p['ownership'])),esc(labels.get(p['quality'],p['quality'])),esc(image['file']),analysis))
        cards.append('<article data-search="%s" data-decision="%s"><header><img src="%s" alt="目标缩略图"><div><h2>%s</h2><p>%s · %s · %s</p></div></header>'
                     '<p>层数参考：%s（未经验证） · clean area：%s µm² · score：%s · 质量：%s</p><p class="note">%s</p><p>%s</p>'
                     '<a href="%s">探索位置</a> · <a href="flakes/%s/flake.json">完整记录/轮廓</a>%s<div class="photos">%s</div></article>' %
                     (esc(' '.join([row['name'],row['sample_group'],row['notes']]).casefold()),esc(row['decision']),esc(row['thumbnail']),
                      esc(row['name']),esc(row['sample_group']),esc(row['id']),esc(labels.get(row['decision'],row['decision'])),esc(row['layers']),esc(row['clean_um2']),
                      esc(row['score']),esc(labels.get(row['quality'],row['quality'])),esc(row['notes']),
                      esc(' · '.join(r['objective']+' '+{'captured':'已拍','pending':'待确认','retake':'需重拍','missing':'未拍'}[r['state']] for r in row['checklist'])),
                      esc(row['context_image']),esc(row['id']),
                      (' · <a href="%s">局部地图</a> · <a href="%s">覆盖次数</a>' % (esc(row['map_image']),esc(row['coverage_image']))) if row.get('map_image') else '',
                      ''.join(photos)))
    page = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Flake Finder · 手动显微镜结果</title><style>
body{font:15px system-ui,sans-serif;margin:0;background:#f6f5fa;color:#24202e}main{max-width:1250px;margin:auto;padding:24px}
h1{color:#5631a8}nav{position:sticky;top:0;background:#fff;padding:12px;border-bottom:1px solid #ddd;display:flex;gap:12px;flex-wrap:wrap}
input,select{font:inherit;padding:8px;border:1px solid #bbb;border-radius:5px}article{background:#fff;padding:20px;margin:16px 0;border:1px solid #dedbe8;border-radius:10px}
header{display:flex;gap:18px;align-items:center}header img{width:130px;height:100px;object-fit:contain;background:#242027}
.photos{display:flex;gap:14px;flex-wrap:wrap}.photos figure{width:260px;margin:12px 0}.photos img{width:260px;height:195px;object-fit:contain;background:#242027}
.note{white-space:pre-wrap}a{color:#5631a8}figcaption{overflow-wrap:anywhere}.hint{color:#655d73}
</style><main><h1>Flake Finder · 结果库</h1><p class="hint">所有层数均保留来源与未验证状态。照片归属、质量复核、空间配准分别记录；待确认/拒绝照片不参与本 flake 的最佳质量汇总。地图位置不是电动台坐标。</p>
<nav><input id="search" type="search" placeholder="搜索 flake、样品或备注"><select id="decision"><option value="all">全部决定</option><option value="keep">保留</option><option value="review">待复核</option><option value="reject">拒绝</option><option value="undecided">未决定</option></select><span id="count"></span><a href="'''+data_prefix+'''manual_flakes.csv">结果 CSV</a><a href="'''+data_prefix+'''flakes.csv">原版字段 CSV</a></nav>'''+''.join(cards)+'''
<script>function filter(){let q=document.getElementById('search').value.toLocaleLowerCase(),d=document.getElementById('decision').value,n=0;document.querySelectorAll('article').forEach(c=>{let visible=c.dataset.search.includes(q)&&(d==='all'||c.dataset.decision===d);c.hidden=!visible;if(visible)n++});document.getElementById('count').textContent=n+' flakes'}document.getElementById('search').addEventListener('input',filter);document.getElementById('decision').addEventListener('change',filter);filter();</script></main></html>'''
    Path(path).write_text(page,encoding='utf8')
    if any(r.get('simulation') for r in rows):
        page=page.replace('<h1>Flake Finder · 结果库</h1>',
                          '<h1>Flake Finder · 合成演示结果</h1><p>合成图像与任意比例尺，仅用于软件流程演示，不用于真实显微镜测量。</p>')
        Path(path).write_text(page,encoding='utf8')


# Keyboard browsing of the offline viewer, as in the original result viewer (docs/scan_guide.md): the arrow keys go to
# the next / previous flake, L swaps the low-magnification view and the high-magnification photograph of the flake,
# the digits 1-9 pick the flake's nth photograph, Esc fits the picture.  Pure function: no DOM, tested under node.
NAVIGATION_JS = r"""
function navigate(flakes, state, key) {
  // state: {flake: index, photo: index or -1}; returns the new state, or null when the key does nothing
  if (!flakes.length) return null;
  var f = state.flake, photos = flakes[f].photos;
  function open(index, photo) { return {flake: index, photo: photo === undefined ? preferred(flakes[index]) : photo}; }
  if (key === 'ArrowRight' || key === 'ArrowDown') return f + 1 < flakes.length ? open(f + 1) : null;
  if (key === 'ArrowLeft' || key === 'ArrowUp') return f > 0 ? open(f - 1) : null;
  if (key === 'l' || key === 'L') {
    var low = photos.findIndex(function (p) { return p.ownership === 'overview'; });
    var high = photos.findIndex(function (p) { return p.ownership !== 'overview' && p.ownership !== 'rejected'; });
    if (low < 0 || high < 0) return null;
    return {flake: f, photo: state.photo === high ? low : high};
  }
  if (/^[1-9]$/.test(key)) return Number(key) <= photos.length ? {flake: f, photo: Number(key) - 1} : null;
  return null;
}
function preferred(flake) {
  var i = flake.photos.findIndex(function (p) { return p.ownership === 'confirmed'; });
  if (i < 0) i = flake.photos.findIndex(function (p) { return p.ownership === 'overview'; });
  return i < 0 ? 0 : i;
}
"""


def write_viewer(output,images,targets):
    data=[dict(id=r['id'],name=r['name'],objective=r['settings']['objective'],file=r['file'],
               width=r['width'],height=r['height'],analysis=r.get('analysis_image'),
               pixel_um=r['settings'].get('pixel_um'),warnings=r.get('detail_analysis',{}).get('warnings',[])) for r in images]
    if any(t.get('simulation') for t in targets):
        for row in data:
            row['warnings']=list(row['warnings'])+['SYNTHETIC DEMO: image/scale are not real microscope measurements.']
    encoded=json.dumps(data,ensure_ascii=False,allow_nan=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    observations=[dict(id=t['id'],name=t['name'],image_id=o['image_id'],roi=o['roi']) for t in targets for o in t['observations']]
    flake_list=[dict(id=t['id'],name=t['name'],photos=[dict(image_id=p['image_id'],objective=p['objective'],ownership=p['ownership'],name=p['name']) for p in t['photos']]) for t in targets]
    flake_data=json.dumps(flake_list,ensure_ascii=False,allow_nan=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    target_data=json.dumps(observations,ensure_ascii=False,allow_nan=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    (output/'viewer-data.js').write_text('window.FLAKE_REPORT_IMAGES='+encoded+';window.FLAKE_REPORT_TARGETS='+target_data+';window.FLAKE_REPORT_FLAKES='+flake_data+';',encoding='utf8')
    page=r'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Flake Finder · 图像检查</title><style>body{margin:0;font:15px system-ui;background:#202027;color:#eee}header{display:flex;gap:10px;align-items:center;flex-wrap:wrap;background:#fff;color:#222;padding:10px}button,select{font:inherit;padding:6px}#viewer{height:calc(100vh - 165px);min-height:300px}a{color:#6638aa}#info{padding:8px;white-space:pre-wrap;font-size:13px}</style>
<header><a href="index.html">← 结果库</a><select id="image"></select><select id="target"><option value="">全部已标记目标</option></select><label><input type="checkbox" id="analysis">分析轮廓</label><button id="fit">适应</button><button id="actual">1:1</button><button id="full">全屏</button><button id="measure" title="快捷键 M：依次点击 A、B 两点，显示距离；Esc 结束">测距 (M)</button><a id="original">原始文件</a></header><div id="viewer"></div><div id="readout" style="padding:6px 8px;font-size:13px;min-height:1.4em;color:#ffd34d"></div><div id="info"></div>
<script src="vendor/openseadragon.min.js"></script><script src="viewer-data.js"></script><script>
const images=window.FLAKE_REPORT_IMAGES,choice=document.getElementById('image'),toggle=document.getElementById('analysis');
const targets=window.FLAKE_REPORT_TARGETS,targetChoice=document.getElementById('target');
images.forEach(im=>{let option=document.createElement('option');option.value=im.id;option.textContent=im.objective+' · '+im.name;choice.appendChild(option)});
let requested=new URLSearchParams(location.search).get('image');if(images.some(im=>im.id===requested))choice.value=requested;
let requestedTarget=new URLSearchParams(location.search).get('target');
{let hash=new URLSearchParams(location.hash.slice(1)),hi=hash.get('image'),ht=hash.get('target');if(hi&&images.some(im=>im.id===hi))choice.value=hi;if(ht)requestedTarget=ht}
const viewer=OpenSeadragon({id:'viewer',showNavigationControl:false,showNavigator:true,crossOriginPolicy:false,maxZoomPixelRatio:8});
function current(){return images.find(im=>im.id===choice.value)}
function showTargets(focus){let im=current();if(!im)return;viewer.clearOverlays();let selected=null;targets.filter(t=>t.image_id===im.id).forEach(t=>{let box=document.createElement('div');box.style.border='2px solid #e3d530';box.style.boxSizing='border-box';box.title=t.name;let r=viewer.viewport.imageToViewportRectangle(...t.roi);viewer.addOverlay({element:box,location:r});if(t.id===targetChoice.value)selected=r});if(focus&&selected)viewer.viewport.fitBounds(new OpenSeadragon.Rect(selected.x-selected.width*.35,selected.y-selected.height*.35,selected.width*1.7,selected.height*1.7),true);}
function populateTargets(){targetChoice.textContent='';let all=document.createElement('option');all.value='';all.textContent='全部已标记目标';targetChoice.appendChild(all);targets.filter(t=>t.image_id===choice.value).forEach(t=>{let option=document.createElement('option');option.value=t.id;option.textContent=t.name;targetChoice.appendChild(option)});if(targets.some(t=>t.image_id===choice.value&&t.id===requestedTarget))targetChoice.value=requestedTarget;}
function open(){let im=current();if(!im)return;toggle.disabled=!im.analysis;viewer.open({type:'image',url:toggle.checked&&im.analysis?im.analysis:im.file});
document.getElementById('original').href=im.file;document.getElementById('info').textContent=im.width+'×'+im.height+' px · '+(im.pixel_um?im.pixel_um+' µm/px（来自项目标定）':'像素尺寸未标定')+' · 滚轮缩放、拖动平移。分析轮廓为 JPEG 预览，原图文件保持不变。\n'+im.warnings.join('\n');}
viewer.addHandler('open',()=>showTargets(false));choice.addEventListener('change',()=>{toggle.checked=false;populateTargets();open()});targetChoice.addEventListener('change',()=>showTargets(true));toggle.addEventListener('change',()=>{let center=viewer.viewport.getCenter(),zoom=viewer.viewport.getZoom();viewer.addOnceHandler('open',()=>{viewer.viewport.panTo(center,true);viewer.viewport.zoomTo(zoom,null,true)});open()});
const flakes=window.FLAKE_REPORT_FLAKES||[];NAVIGATION_PLACEHOLDER
let nav={flake:0,photo:-1};
function showFlake(state){let flake=flakes[state.flake],photo=flake.photos[state.photo];if(!photo||!images.some(im=>im.id===photo.image_id))return;nav=state;choice.value=photo.image_id;toggle.checked=false;requestedTarget=flake.id;populateTargets();targetChoice.value=flake.id;rememberView();viewer.addOnceHandler('open',()=>showTargets(true));open();}
// Measure (the original viewer's M): click A, then B; the distance in px and, with a calibrated scale, in um.  Points are kept in
// the original photograph's pixels (the analysis preview may be a different size: scaled by the tile source's size).
let meas=null;
function toPhoto(point){let size=viewer.world.getItemAt(0).getContentSize(),im=current();return {x:point.x*im.width/size.x,y:point.y*im.height/size.y}}
function measureText(points){let im=current(),f=n=>n.toFixed(1);if(!points.length)return '测距：点击 A 点（Esc 结束）';
  let a=points[0],text='A ('+f(a.x)+', '+f(a.y)+') px';if(points.length<2)return text+' · 点击 B 点';
  let b=points[1],d=Math.hypot(b.x-a.x,b.y-a.y);return text+' · B ('+f(b.x)+', '+f(b.y)+') px · 距离 '+f(d)+' px'+(im.pixel_um?' = '+(d*im.pixel_um).toFixed(2)+' µm':'（像素尺寸未标定，无 µm）')}
function drawMeasure(){document.querySelectorAll('.measure-mark').forEach(n=>viewer.removeOverlay(n));if(!meas)return;let size=viewer.world.getItemAt(0).getContentSize(),im=current();
  meas.forEach((p,i)=>{let mark=document.createElement('div');mark.className='measure-mark';mark.textContent='AB'[i];mark.style.cssText='color:#ff4d6d;font:700 14px system-ui;text-shadow:0 0 3px #000;border:2px solid #ff4d6d;border-radius:50%;width:12px;height:12px;line-height:12px;text-align:center;box-sizing:content-box';
    viewer.addOverlay({element:mark,location:viewer.viewport.imageToViewportCoordinates(p.x*size.x/im.width,p.y*size.y/im.height),placement:OpenSeadragon.Placement.CENTER,checkResize:false})});
  if(meas.length===2){let line=document.createElementNS('http://www.w3.org/2000/svg','svg');line.setAttribute('class','measure-mark');line.setAttribute('viewBox','0 0 '+size.x+' '+size.y);line.setAttribute('preserveAspectRatio','none');line.style.pointerEvents='none';
    let [a,b]=meas.map(p=>[p.x*size.x/im.width,p.y*size.y/im.height]);line.innerHTML='<line x1="'+a[0]+'" y1="'+a[1]+'" x2="'+b[0]+'" y2="'+b[1]+'" stroke="#ff4d6d" stroke-width="2" vector-effect="non-scaling-stroke" stroke-dasharray="6 4"/>';
    viewer.addOverlay({element:line,location:new OpenSeadragon.Rect(0,0,1,size.y/size.x)})}
  document.getElementById('readout').textContent=measureText(meas)}
function setMeasure(on){meas=on?[]:null;document.getElementById('measure').style.fontWeight=on?'700':'';if(!on){document.querySelectorAll('.measure-mark').forEach(n=>viewer.removeOverlay(n));document.getElementById('readout').textContent=''}else drawMeasure()}
document.getElementById('measure').onclick=()=>setMeasure(meas===null);
// Cursor read-out (the original viewer's bottom-left coordinates): photograph pixels and, with a scale, um from the top-left corner (relative: no stage coordinates)
new OpenSeadragon.MouseTracker({element:viewer.canvas,moveHandler:e=>{if(meas!==null||!viewer.world.getItemCount())return;let q=toPhoto(viewer.viewport.viewerElementToImageCoordinates(e.position)),im=current();
  if(q.x<0||q.y<0||q.x>im.width||q.y>im.height){document.getElementById('readout').textContent='';return}
  document.getElementById('readout').textContent='光标 ('+q.x.toFixed(0)+', '+q.y.toFixed(0)+') px'+(im.pixel_um?' · 距左上角 ('+(q.x*im.pixel_um).toFixed(1)+', '+(q.y*im.pixel_um).toFixed(1)+') µm':'')}});
viewer.addHandler('canvas-click',e=>{if(meas===null||!e.quick||!viewer.world.getItemCount())return;e.preventDefaultAction=true;if(meas.length>=2)meas=[];
  meas.push(toPhoto(viewer.viewport.viewerElementToImageCoordinates(e.position)));drawMeasure()});
viewer.addHandler('open',()=>{if(meas!==null){meas=[];drawMeasure()}});
// Orientation (the original viewer's R): rotate by 90 degrees, kept for every photo so it can match what the eyepiece shows.
// The original's H / V mirrors are left out: OpenSeadragon 4.1 does not move its overlays (flake boxes, measure marks) with a mirror.
let orient={rot:0};
function applyOrient(){viewer.viewport.setRotation(orient.rot,true)}
viewer.addHandler('open',applyOrient);
function reorient(change){change();applyOrient();if(meas!==null)drawMeasure()}
// A link that returns to the flake and photo shown (hash only, so it also works from a file:// page)
function rememberView(){try{history.replaceState(null,'','#image='+encodeURIComponent(choice.value)+(targetChoice.value?'&target='+encodeURIComponent(targetChoice.value):''))}catch(e){}}
choice.addEventListener('change',rememberView);targetChoice.addEventListener('change',rememberView);
document.addEventListener('keydown',e=>{if(e.ctrlKey||e.metaKey||e.altKey)return;let tag=(document.activeElement||{}).tagName;if(tag==='INPUT'||tag==='TEXTAREA'||tag==='SELECT')return;
if(e.key==='m'||e.key==='M'){setMeasure(meas===null);e.preventDefault();return}
if(e.key==='r'||e.key==='R'){reorient(()=>{orient.rot=(orient.rot+(e.key==='r'?90:270))%360});e.preventDefault();return}

if(e.key==='Escape'){if(meas!==null)setMeasure(false);else viewer.viewport.goHome();return}
if(!flakes.length)return;let shown=flakes.findIndex(f=>f.photos.some(p=>p.image_id===choice.value));let index=flakes.findIndex(f=>f.id===targetChoice.value);if(index<0)index=Math.max(0,shown);let at=flakes[index].photos.findIndex(p=>p.image_id===choice.value);nav={flake:index,photo:at>=0?at:preferred(flakes[index])};
let next=navigate(flakes,nav,e.key);if(next){e.preventDefault();showFlake(next)}});
document.getElementById('fit').onclick=()=>viewer.viewport.goHome();document.getElementById('actual').onclick=()=>viewer.viewport.zoomTo(viewer.viewport.imageToViewportZoom(1));document.getElementById('full').onclick=()=>viewer.setFullScreen(!viewer.isFullPage());populateTargets();viewer.addOnceHandler('open',()=>showTargets(Boolean(targetChoice.value)));open();
</script></html>'''
    page=page.replace('NAVIGATION_PLACEHOLDER',NAVIGATION_JS)
    (output/'viewer.html').write_text(page,encoding='utf8')
