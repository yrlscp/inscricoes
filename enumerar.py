# -*- coding: utf-8 -*-
from qgis.core import (
    QgsProcessing, QgsProcessingAlgorithm, QgsProcessingParameterFeatureSource,
    QgsProcessingParameterField, QgsProcessingParameterString, QgsProcessingParameterFeatureSink,
    QgsFeature, QgsGeometry, QgsSpatialIndex, QgsFields, QgsField, QgsWkbTypes, QgsFeatureSink
)
from qgis.PyQt.QtCore import QVariant
import math
from collections import defaultdict, deque

class EnumerarLinhasPorQuadraHorario(QgsProcessingAlgorithm):
    """
    Enumera, por componente conectado e por idquadra, as linhas em sentido horário.
    A primeira é a mais próxima da camada de pontos fornecida.
    """

    PARAM_POINTS = 'POINTS'
    PARAM_LINES = 'LINES'
    PARAM_IDFIELD = 'ID_FIELD'
    PARAM_ORDERFIELD = 'ORDER_FIELD'
    OUTPUT = 'OUTPUT'

    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.PARAM_POINTS,
                'Camada de pontos (início da enumeração)',
                [QgsProcessing.TypeVectorPoint]
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.PARAM_LINES,
                'Camada de linhas (a enumerar)',
                [QgsProcessing.TypeVectorLine]
            )
        )
        self.addParameter(
            QgsProcessingParameterField(
                self.PARAM_IDFIELD,
                'Campo "idquadra" (nas linhas)',
                parentLayerParameterName=self.PARAM_LINES,
                type=QgsProcessingParameterField.Any
            )
        )
        self.addParameter(
            QgsProcessingParameterString(
                self.PARAM_ORDERFIELD,
                'Nome do campo de saída para a ordem',
                defaultValue='ordem'
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT,
                'Linhas enumeradas'
            )
        )

    def name(self):
        return 'enumerar_linhas_idquadra_horario'

    def displayName(self):
        return 'Enumerar linhas por idquadra (sentido horário, início no mais próximo de pontos)'

    def group(self):
        return 'CTM EGL - Utilitários'

    def groupId(self):
        return 'ctm_egl_utils'

    def shortHelpString(self):
        return (
            'Para cada valor de idquadra, encontra componentes conectados,\n'
            'ordena as linhas em sentido horário pelo ângulo do ponto médio\n'
            'em relação ao centróide do componente e numera a partir da\n'
            'linha mais próxima de qualquer ponto da camada de referência.'
        )

    # Necessário para o Processing montar a interface
    def createInstance(self):
        return EnumerarLinhasPorQuadraHorario()

    # ---------- utilidades geométricas ----------
    @staticmethod
    def midpoint_point(geom):
        """
        Retorna um ponto no meio do comprimento da linha.
        Compatível com LineString e MultiLineString, mesmo em versões em que
        QgsLineString não tem .interpolate().
        """
        from qgis.core import QgsWkbTypes, QgsGeometry, QgsPointXY

        def _mid_along_qgeom(qgeom: QgsGeometry):
            if qgeom is None or qgeom.isEmpty():
                return None
            try:
                # caminho ideal: usar interpolate no meio do comprimento
                half = qgeom.length() / 2.0
                return qgeom.interpolate(half).asPoint()
            except Exception:
                # fallback: caminhar pelos vértices e interpolar no meio
                pts = qgeom.asPolyline()
                if not pts:
                    mpoly = qgeom.asMultiPolyline()
                    if mpoly:
                        def _plen(seq):
                            d = 0.0
                            for i in range(1, len(seq)):
                                d += seq[i-1].distance(seq[i])
                            return d
                        pts = max(mpoly, key=_plen, default=[])
                if pts and len(pts) >= 2:
                    total = 0.0
                    for i in range(1, len(pts)):
                        total += pts[i-1].distance(pts[i])
                    alvo = total / 2.0
                    acum = 0.0
                    for i in range(1, len(pts)):
                        seg = pts[i-1].distance(pts[i])
                        if acum + seg >= alvo and seg > 0:
                            t = (alvo - acum) / seg
                            x = pts[i-1].x() + t * (pts[i].x() - pts[i-1].x())
                            y = pts[i-1].y() + t * (pts[i].y() - pts[i-1].y())
                            return QgsPointXY(x, y)
                        acum += seg
            return None

        if geom is None or geom.isEmpty() or geom.type() != QgsWkbTypes.LineGeometry:
            return None

        # SINGLE: usa diretamente QgsGeometry
        if not QgsWkbTypes.isMultiType(geom.wkbType()):
            return _mid_along_qgeom(geom)

        # MULTI: escolher a parte mais longa, convertendo para QgsGeometry
        try:
            coll = geom.constGet()  # QgsGeometryCollection (ex.: QgsMultiLineString)
            if coll is None or coll.numGeometries() == 0:
                return None
            max_len = -1.0
            best = None
            for i in range(coll.numGeometries()):
                part = coll.geometryN(i)                  # QgsLineString
                part_geom = QgsGeometry(part.clone())     # envolver em QgsGeometry
                l = part_geom.length()
                if l > max_len:
                    max_len = l
                    best = part_geom
            return _mid_along_qgeom(best) if best is not None else None
        except Exception:
            # fallback final
            mpoly = geom.asMultiPolyline()
            if not mpoly:
                poly = geom.asPolyline()
                if poly:
                    g = QgsGeometry.fromPolylineXY(poly)
                    return _mid_along_qgeom(g)
                return None
            def _plen(seq):
                d = 0.0
                for i in range(1, len(seq)):
                    d += seq[i-1].distance(seq[i])
                return d
            seq = max(mpoly, key=_plen, default=None)
            if not seq:
                return None
            g = QgsGeometry.fromPolylineXY(seq)
            return _mid_along_qgeom(g)

    @staticmethod
    def centroid_of_points(points):
        """Centróide simples (média) de uma lista de QgsPointXY."""
        if not points:
            return None
        sx = sum(p.x() for p in points)
        sy = sum(p.y() for p in points)
        n = float(len(points))
        from qgis.core import QgsPointXY
        return QgsPointXY(sx / n, sy / n)

    @staticmethod
    def angle_clockwise_from_north(center, pt):
        """Ângulo em graus, 0° = Norte, sentido horário (0..360)."""
        dx = pt.x() - center.x()
        dy = pt.y() - center.y()
        ang_east_ccw = math.degrees(math.atan2(dy, dx))  # -180..180, 0=Este, CCW+
        ang_north_cw = (450.0 - ang_east_ccw) % 360.0    # 0=Norte, horário
        return ang_north_cw

    # ---------- conectividade ----------
    @staticmethod
    def build_connected_components(features, geom_accessor=lambda f: f.geometry()):
        """Divide features em componentes conectados (intersect/touch) usando índice espacial."""
        if not features:
            return []

        # Índice espacial compatível (cria vazio e adiciona)
        sindex = QgsSpatialIndex()
        sindex.addFeatures(features)

        id_to_feat = {f.id(): f for f in features}
        visited = set()
        components = []

        for f in features:
            if f.id() in visited:
                continue
            comp = []
            q = deque([f])
            visited.add(f.id())
            while q:
                cur = q.popleft()
                comp.append(cur)
                cur_geom = geom_accessor(cur)
                if cur_geom is None or cur_geom.isEmpty():
                    continue
                cand_ids = sindex.intersects(cur.geometry().boundingBox())
                for cid in cand_ids:
                    if cid in visited or cid == cur.id():
                        continue
                    cf = id_to_feat[cid]
                    g = geom_accessor(cf)
                    if g is None or g.isEmpty():
                        continue
                    if cur_geom.touches(g) or cur_geom.intersects(g):
                        visited.add(cid)
                        q.append(cf)
            components.append(comp)
        return components

    def processAlgorithm(self, parameters, context, feedback):
        point_src = self.parameterAsSource(parameters, self.PARAM_POINTS, context)
        line_src = self.parameterAsSource(parameters, self.PARAM_LINES, context)
        id_fields = self.parameterAsFields(parameters, self.PARAM_IDFIELD, context)
        if not id_fields:
            raise QgsProcessingException('Selecione o campo "idquadra".')
        id_field = id_fields[0]
        order_field_name = self.parameterAsString(parameters, self.PARAM_ORDERFIELD, context)

        if point_src is None or line_src is None:
            raise QgsProcessingException('Fontes inválidas.')

        # saída: campos + novo campo ordem (se não existir)
        out_fields = QgsFields(line_src.fields())
        if out_fields.indexFromName(order_field_name) == -1:
            out_fields.append(QgsField(order_field_name, QVariant.Int))

        (sink, sink_id) = self.parameterAsSink(
            parameters, self.OUTPUT, context, out_fields,
            line_src.wkbType(), line_src.sourceCrs()
        )
        if sink is None:
            raise QgsProcessingException('Não foi possível criar a camada de saída.')

        # --- índice espacial de pontos (compatível) ---
        point_feats = list(point_src.getFeatures())
        p_index = QgsSpatialIndex()
        if point_feats:
            p_index.addFeatures(point_feats)
        feat_points = {f.id(): f for f in point_feats}

        # agrupar linhas por idquadra
        by_id = defaultdict(list)
        for f in line_src.getFeatures():
            val = f[id_field]
            by_id[val].append(f)

        total_ids = len(by_id)
        done_ids = 0

        for quadra_val, feats in by_id.items():
            if feedback.isCanceled():
                break

            done_ids += 1
            feedback.setProgress(int(100.0 * done_ids / max(total_ids, 1)))

            # componentes conectados
            components = self.build_connected_components(feats)

            for comp in components:
                # pontos médios e centróide do componente
                mids = []
                for lf in comp:
                    mp = self.midpoint_point(lf.geometry())
                    if mp is not None:
                        mids.append(mp)
                if not mids:
                    for lf in comp:
                        out_f = QgsFeature(out_fields)
                        out_f.setGeometry(lf.geometry())
                        out_f.setAttributes(lf.attributes())
                        sink.addFeature(out_f, QgsFeatureSink.FastInsert)
                    continue

                center = self.centroid_of_points(mids)

                # ângulo horário por feature
                comp_items = []
                for lf in comp:
                    mp = self.midpoint_point(lf.geometry())
                    ang = 0.0 if mp is None else self.angle_clockwise_from_north(center, mp)
                    comp_items.append((lf, ang))

                comp_items.sort(key=lambda t: t[1])

                # primeira = linha mais próxima de QUALQUER ponto de referência
                def nearest_point_distance_to_line(line_feat):
                    if not point_feats:
                        return float('inf')
                    mp = self.midpoint_point(line_feat.geometry())
                    if mp is None:
                        return float('inf')
                    nn_ids = p_index.nearestNeighbor(mp, 5)  # 5 vizinhos
                    dmin = float('inf')
                    for pid in nn_ids:
                        pf = feat_points.get(pid)
                        if pf is None:
                            continue
                        geom_p = pf.geometry()
                        if geom_p is None or geom_p.isEmpty():
                            continue
                        d = line_feat.geometry().distance(geom_p)
                        if d < dmin:
                            dmin = d
                    return dmin

                dist_list = [(i, nearest_point_distance_to_line(item[0])) for i, item in enumerate(comp_items)]
                start_idx = min(range(len(dist_list)), key=lambda k: dist_list[k][1]) if dist_list else 0

                ordered = comp_items[start_idx:] + comp_items[:start_idx]

                # grava 1..n
                for ord_i, (lf, _) in enumerate(ordered, start=1):
                    out_f = QgsFeature(out_fields)
                    out_f.setGeometry(lf.geometry())
                    attrs = list(lf.attributes())
                    idx = out_fields.indexFromName(order_field_name)
                    if idx >= 0:
                        if len(attrs) == out_fields.size():
                            attrs[idx] = ord_i
                        elif len(attrs) == out_fields.size() - 1:
                            attrs.append(ord_i)
                        else:
                            attrs = (attrs + [None] * out_fields.size())[:out_fields.size()]
                            attrs[idx] = ord_i
                    out_f.setAttributes(attrs)
                    sink.addFeature(out_f, QgsFeatureSink.FastInsert)

        return {self.OUTPUT: sink_id}
