from flask import Blueprint
from utils.db import db, ma
from sqlalchemy import Enum
from sqlalchemy.orm import relationship
from sqlalchemy import Column, Integer, String, ForeignKey
from marshmallow_sqlalchemy import SQLAlchemyAutoSchema





publicacion_imagen_video = Blueprint('publicacion_imagen_video', __name__)

class Public_imagen_video(db.Model):
    __tablename__ = 'publicacion_imagen_video'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    publicacion_id = db.Column(db.Integer,nullable=False)
    imagen_id = db.Column(db.Integer,nullable=False)
    video_id = db.Column(db.Integer,nullable=False)
    fecha_creacion = db.Column(db.DateTime)
    media_type = db.Column(Enum('imagen', 'video', name='media_types'), nullable=False)
    size = db.Column(db.Float)
    
    # Relaciones
    #publicacion = relationship("Publicacion", back_populates="publicacion_imagen_video")
    #imagen = relationship("Imagen", back_populates="publicaciones_imagen")
    #video = relationship("Video", back_populates="publicaciones_video")

  

    def __init__(self, publicacion_id, imagen_id=None, video_id=None, fecha_creacion=None, media_type=None,size=None):
        self.publicacion_id = publicacion_id
        self.imagen_id = imagen_id
        self.video_id = video_id        
        self.fecha_creacion = fecha_creacion if fecha_creacion else db.func.current_timestamp()
        self.media_type = media_type
        self.size = size
    def __repr__(self):
        return f"Public_imagen_video(id={self.id}, publicacion_id={self.publicacion_id}, imagen_id={self.imagen_id}, video_id={self.video_id}, fecha_creacion={self.fecha_creacion},media_type={self.media_type},size={self.size})"

            
class MerShema(SQLAlchemyAutoSchema):
    class Meta:
        model = Public_imagen_video  # Indica que este esquema está basado en el modelo Image
        load_instance = True  # Permite que las instancias de modelos se carguen directamente

# Instancia del esquema
mer_schema = MerShema()
