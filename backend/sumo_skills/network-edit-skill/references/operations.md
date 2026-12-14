核心实现位于 backend/infrastructure/sumo/network_edit.py；共享只读目录位于 network_query.py；共同处理模块位于 network_processing.py。
使用 SUMO PlainXML 导出和 netconvert 重建，从而重新计算车道及路口依赖。只修复有依据的连接错误，不创建虚构道路桥接断开的地理区域。
