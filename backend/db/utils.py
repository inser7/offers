import string

from geoalchemy2 import Geometry as GeometryBase
from geoalchemy2.shape import to_shape
from geojson_pydantic import Point
from geojson_pydantic.geometries import Geometry
from pydantic import TypeAdapter
from pynanoid import generate
from shapely.geometry import mapping, shape
from sqlalchemy import TypeDecorator
from sqlalchemy.dialects.postgresql import JSONB as JSONB_
from sqlmodel import AutoString


def get_id():
    return generate(string.ascii_lowercase + string.digits)


class Geometry(GeometryBase):
    type: Geometry = Geometry

    def result_processor(self, *args, **kwargs):
        fn = super().result_processor(*args, **kwargs)

        def process(value, *args, **kwargs):
            if (res := fn(value, *args, **kwargs)) is None:
                return None
            return self.type.model_validate(mapping(to_shape(res)))

        return process

    def bind_processor(self, *args, **kwargs):
        fn = super().bind_processor(*args, **kwargs)

        def process(value, *args, **kwargs):
            return fn(value if value is None else shape(value).wkt, *args, **kwargs)

        return process


GeometryPoint = type("Geometry", (Geometry,), {"type": Point})


class SQLType(TypeDecorator):
    impl = AutoString
    cache_ok = True

    def __init__(self, type: any = None, sa_type: any = None):
        self.type_adapter = TypeAdapter(type if type is not None else str)

        if sa_type is not None:
            self.impl = sa_type

        self.sa_type = self.impl
        self.__module__ = self.sa_type.__module__

        super().__init__()

    def process_bind_param(self, value, dialect):
        return value if value is None else self.type_adapter.dump_python(value, mode="json")

    def process_result_value(self, value, dialect):
        return value if value is None else self.type_adapter.validate_python(value)

    """
        FYI: __repr__ and __module__ are required to keep impl's type in migrations
    """

    def __repr__(self):
        return self.impl.__repr__()


class JSONBType(SQLType):
    impl = JSONB_

    def __init__(self, type: any = dict):  # TODO: what if incoming type is array?
        super().__init__(type)

    def __repr__(self):
        return self.impl.__repr__()

    __module__ = "sqlalchemy.dialects.postgresql"
